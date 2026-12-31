/* 聊天线索研判台 - 前端逻辑（原生 JS，无外部依赖） */
const $ = (s, el) => (el || document).querySelector(s);
const $$ = (s, el) => Array.from((el || document).querySelectorAll(s));

const state = {
  cfg: null,
  labels: [],
  batches: [],
  activeJob: null,
  jobTimer: null,
  batchId: null,
  preview: null,
  file: null,
  findings: [],
  merged: [],
  groups: [],
  members: [],
  currentGroup: '',
  modalFinding: null,
  searchKey: '',
  searchOffset: 0,
  leadSeverity: '',   // 统计卡片“高危线索”筛选：'高' 或 ''
  leadEvIssue: false, // 统计卡片“证据存疑”筛选
  draftProviders: [],
  draftActive: '',
};

const PRESETS = [
  { key: 'deepseek', label: 'DeepSeek', base_url: 'http://127.0.0.1:9000/v1', model: 'deepseek-chat', api_style: 'openai', title: 'DeepSeek（OpenAI 兼容）' },
  { key: 'glm', label: '智谱 GLM', base_url: 'http://127.0.0.1:9001/v1', model: 'glm-4-plus', api_style: 'openai', title: '智谱 GLM（OpenAI 兼容）' },
  { key: 'ollama', label: '本地 Ollama', base_url: 'http://127.0.0.1:11434/v1', model: 'qwen2.5:14b', api_style: 'openai', title: '本地 Ollama（OpenAI 兼容）' },
  { key: 'vllm', label: '本地 vLLM', base_url: 'http://127.0.0.1:8000/v1', model: 'Qwen2.5-32B-Instruct', api_style: 'openai', title: '本地 vLLM / SGLang（OpenAI 兼容）' },
  { key: 'claude', label: 'Claude 兼容网关', base_url: 'http://127.0.0.1:9100', model: 'claude-sonnet-4-20250514', api_style: 'anthropic', title: 'Claude / Anthropic 兼容网关（/messages 协议）' },
  { key: '', label: '', base_url: '', model: '', api_style: 'openai', title: '自定义（空白配置）' },
];

const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function toast(msg, type) {
  const box = $('#toastBox');
  const el = document.createElement('div');
  el.className = 'toast ' + (type || '');
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .3s'; setTimeout(() => el.remove(), 320); }, 3200);
}

async function api(path, opts) {
  const res = await fetch(path, opts || {});
  let data = null;
  try { data = await res.json(); } catch (e) { /* ignore */ }
  if (!res.ok) throw new Error((data && data.error) || ('请求失败 ' + res.status));
  return data;
}

function post(path, body) {
  return api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
}

/* ============================== 选项卡 ============================== */
function switchTab(name) {
  $$('#tabs button').forEach((b) => b.classList.toggle('on', b.dataset.tab === name));
  $$('main .tab').forEach((s) => s.classList.toggle('on', s.id === 'tab-' + name));
  try { if (location.hash !== '#' + name) history.replaceState(null, '', '#' + name); } catch (e) { /* ignore */ }
  if (name === 'lead') enterLead();
  if (name === 'search') enterSearch();
  if (name === 'settings') renderSettings();
}

/* ============================== 全局状态 ============================== */
async function refreshState() {
  const s = await api('/api/state');
  state.cfg = s.config;
  state.labels = s.labels || [];
  state.batches = s.batches || [];
  state.activeJob = s.active_job || state.activeJob;
  renderModeBadge();
  renderProviderSel();
  fillBatchSelects();
}

function renderModeBadge() {
  const b = $('#modeBadge');
  if (!state.cfg) return;
  if (state.cfg.mock) {
    b.textContent = '演示模式 · 规则生成示例结果';
    b.className = 'mode demo';
  } else {
    const p = state.cfg.providers[state.cfg.active] || {};
    b.textContent = '已接入 ' + (p.label || state.cfg.active) + ' · ' + (p.model || '未设置模型');
    b.className = 'mode live';
  }
}

function renderProviderSel(prefer) {
  const sel = $('#providerSel');
  if (!sel || !state.cfg) return;
  const cur = prefer || sel.value;
  const keys = Object.keys(state.cfg.providers);
  sel.innerHTML = Object.entries(state.cfg.providers).map(([k, p]) =>
    '<option value="' + k + '">' + esc(p.label || k) + '（' + esc(p.model || '未设置模型') + '）</option>').join('');
  // 首次渲染或当前选择已不存在时默认选中设置里的 active；显式传入 prefer（如保存设置后）则优先用它
  sel.value = (cur && keys.includes(cur)) ? cur : (keys.includes(state.cfg.active) ? state.cfg.active : (keys[0] || ''));
  sel.disabled = !!state.cfg.mock;
  $('#mockHint').textContent = state.cfg.mock ? '演示模式：直接点“开始研判”，用关键词规则出示例结果，不调用模型。' : '';
}

/* ============================== 导入 ============================== */
function renderBatches() {
  const box = $('#batchesBox');
  if (!state.batches.length) {
    box.innerHTML = '<div class="empty">还没有导入任何批次，先在上方选择聊天记录文件。</div>';
    return;
  }
  let h = '<table class="tbl"><thead><tr><th>#</th><th>批次</th><th>来源文件 / SHA-256</th><th class="num">消息</th><th class="num">群组</th>' +
    '<th class="num">窗口(已完成)</th><th class="num">线索(高危)</th><th>导入时间</th><th>操作</th></tr></thead><tbody>';
  for (const b of state.batches) {
    h += '<tr data-id="' + b.id + '">' +
      '<td>' + b.id + '</td>' +
      '<td><b>' + esc(b.name) + '</b>' + (b.note ? '<div class="warn" style="margin:4px 0 0">' + esc(b.note) + '</div>' : '') + '</td>' +
      '<td class="clip">' + esc(b.source) + '<div class="mono">' + esc((b.sha256 || '').slice(0, 20)) + '…</div></td>' +
      '<td class="num">' + b.msg_count + '</td>' +
      '<td class="num">' + b.group_count + '</td>' +
      '<td class="num">' + b.wins + '（' + b.done_wins + '）</td>' +
      '<td class="num">' + b.find_count + (b.high_count ? ' <span class="badge red">高危 ' + b.high_count + '</span>' : '') + '</td>' +
      '<td class="muted" style="font-size:12px">' + esc(b.imported_at) + '</td>' +
      '<td class="acts">' +
      (state.activeJob && state.activeJob.status === 'running' && state.activeJob.batch_id === b.id
        ? '<button class="btn sm danger" data-act="stop">停止研判</button> '
        : (b.wins === 0
          ? '<button class="btn sm primary" data-act="win">生成窗口</button> '
          : '<button class="btn sm primary" data-act="analyze">开始研判</button> ')) +
      (b.wins === 0 ? '' : '<button class="btn sm" data-act="groups">群组</button> ' +
        '<button class="btn sm" data-act="wins">窗口</button> <button class="btn sm" data-act="rebuild">重新生成窗口</button> ') +
      '<button class="btn sm" data-act="leads">看线索</button> ' +
      '<button class="btn sm" data-act="export">导出</button> ' +
      '<button class="btn sm danger" data-act="del">删除</button>' +
      '</td></tr>';
  }
  h += '</tbody></table>';
  box.innerHTML = h;
}

async function onFilePicked(file) {
  if (!file) return;
  state.file = file;
  const box = $('#previewBox');
  box.classList.remove('hidden');
  box.innerHTML = '<div class="muted">正在解析 ' + esc(file.name) + ' …</div>';
  try {
    const res = await api('/api/import/preview?filename=' + encodeURIComponent(file.name), { method: 'POST', body: file });
    state.preview = res;
    renderPreview();
  } catch (e) {
    box.innerHTML = '<div class="warn">解析失败：' + esc(e.message) + '</div>';
    state.preview = null;
  }
}

function renderPreview() {
  const r = state.preview;
  const box = $('#previewBox');
  if (!r) return;
  const glist = r.groups || [];
  let h = '<div class="pstat"><span>识别格式：<b>' + esc(r.format) + '</b></span><span>解析消息：<b>' + r.total + '</b> 条</span>' +
    '<span>群组：<b>' + glist.length + '</b> 个</span><span>群组×成员：<b>' + (r.speaker_pairs || 0) + '</b> 组</span><span>未识别行：<b>' + r.bad_lines + '</b></span>' +
    '<span class="mono">SHA-256 ' + esc((r.sha256 || '').slice(0, 24)) + '…</span></div>';
  for (const w of (r.warnings || [])) h += '<div class="warn">' + esc(w) + '</div>';
  if (r.bad_lines > 0) h += '<div class="warn">有 ' + r.bad_lines + ' 行未能识别为“时间 [用户ID] 发送人: 内容”，请确认导出格式；这些行不会入库。</div>';
  if (glist.length) {
    h += '<div class="chips">' + glist.map((g) =>
      '<span class="badge blue">' + esc(g.group_name) + ' <span class="mono">' + esc(g.group_id) + '</span> · ' + g.messages + ' 条 / ' + g.users + ' 人</span>').join(' ') + '</div>';
  }
  h += '<div class="muted" style="font-size:12px;margin:8px 0 6px">解析预览（前 ' + r.sample.length + ' 条，确认无误后再导入）：</div>';
  h += '<div style="max-height:280px;overflow:auto;border:1px solid var(--line);border-radius:8px"><table class="tbl"><thead><tr><th>群组ID</th><th>群名称</th><th>用户ID</th><th>发送人</th><th>关联手机</th><th>所属区域</th><th>时间</th><th>内容</th></tr></thead><tbody>';
  for (const m of r.sample) {
    h += '<tr><td class="mono">' + esc(m.group_id) + '</td><td>' + esc(m.group_name) + '</td><td class="mono">' + esc(m.user_id) + '</td><td>' + esc(m.sender) + '</td>' +
      '<td>' + esc(m.phone || '-') + '</td><td>' + esc(m.region || '-') + '</td>' +
      '<td style="white-space:nowrap">' + esc(m.ts) + '</td><td class="clip">' + esc(m.content) + '</td></tr>';
  }
  h += '</tbody></table></div>';
  h += '<div class="ctrl-row" style="margin-top:12px"><label>批次名称 <input type="text" id="batchName" value="' + esc((state.file ? state.file.name : '聊天记录').replace(/\.[^.]+$/, '')) + '" style="width:260px"></label>' +
    '<button class="btn primary" id="btnCommit">确认导入 ' + r.total + ' 条</button>' +
    '<button class="btn" id="btnCancelPreview">取消</button></div>';
  box.innerHTML = h;
  $('#btnCommit').onclick = commitImport;
  $('#btnCancelPreview').onclick = () => { state.preview = null; state.file = null; box.classList.add('hidden'); $('#fileInput').value = ''; };
}

async function commitImport() {
  if (!state.file) return;
  const name = ($('#batchName').value || '').trim();
  const btn = $('#btnCommit');
  btn.disabled = true; btn.textContent = '导入中…';
  try {
    const url = '/api/import/commit?filename=' + encodeURIComponent(state.file.name) + '&name=' + encodeURIComponent(name);
    const res = await api(url, { method: 'POST', body: state.file });
    toast('导入成功：' + res.total + ' 条消息，批次 #' + res.batch_id, 'ok');
    state.preview = null; state.file = null;
    $('#previewBox').classList.add('hidden');
    $('#fileInput').value = '';
    state.batchId = res.batch_id;
    await refreshState();
    renderBatches();
    await openGroups(res.batch_id);
  } catch (e) {
    toast(e.message, 'err');
    btn.disabled = false; btn.textContent = '确认导入';
  }
}

async function buildWindows(id) {
  try {
    const r = await post('/api/batches/' + id + '/build-windows', {});
    toast(r.message || ('已生成 ' + r.created + ' 个窗口'), 'ok');
    await refreshState();
    renderBatches();
    await openWindows(id);
  } catch (e) { toast(e.message, 'err'); }
}

async function rebuildWindows(id) {
  const b = state.batches.find((x) => x.id === id);
  if (!confirm('重新生成批次 #' + id + '「' + (b ? b.name : '') + '」的分析窗口？\n将清空该批次现有 ' +
      (b ? b.wins : 0) + ' 个窗口及其线索、人员研判与任务记录，并按当前窗口字符上限重新划分。')) return;
  try {
    const r = await post('/api/batches/' + id + '/build-windows', { force: true });
    toast(r.message || ('已重新生成 ' + r.created + ' 个窗口'), 'ok');
    await refreshState();
    renderBatches();
    await openWindows(id);
  } catch (e) { toast(e.message, 'err'); }
}

async function openWindows(id) {
  const panel = $('#winPanel');
  const gp = $('#groupPanel');
  if (gp) gp.classList.add('hidden');
  try {
    const data = await api('/api/batches/' + id + '/windows');
    state.winBatchId = id;
    if (!data.total_windows) { toast('该批次还没有生成分析窗口', 'warn'); panel.classList.add('hidden'); return; }
    let h = '<h3>窗口划分 · 批次 ' + esc(data.batch_name || ('#' + id)) +
      ' <span class="hint">单群聊窗口字符数 ' + data.window_chars + '（可在“数据导入”调整）· 共 ' + data.total_windows +
      ' 个窗口；按群组划分，整群不足一窗则归并一窗，超限按最小所需窗口数平均切分</span></h3>' +
      '<div style="margin:0 0 6px"><button class="btn sm" data-wact="rebuild">按当前参数重新生成窗口</button></div>';
    for (const g of data.groups) {
      h += '<div class="wgroup"><div class="wg-head"><b>' + esc(g.group_name) + '</b> <span class="mono">' + esc(g.group_id) + '</span>' +
        ' · ' + g.msgs + ' 条 · ' + g.speakers + ' 人 · 内容字数 ' + g.plan_chars + ' / 上限 ' + data.window_chars +
        ' → 最小所需 ' + g.need_windows + ' 窗，实际 ' + g.windows.length + ' 窗</div>';
      if (!g.windows.length) {
        h += '<div class="muted" style="font-size:12px;padding:2px 0">该群组尚未生成窗口</div></div>';
        continue;
      }
      h += '<table class="tbl"><thead><tr><th>窗口</th><th class="num">消息</th><th class="num">字数</th><th>时间范围</th><th>状态</th><th>窗口原文</th></tr></thead><tbody>';
      for (const w of g.windows) {
        const st = w.status === 'done' ? '<span class="badge green">已研判</span>'
          : (w.status === 'error'
            ? '<span class="badge red">失败</span>' + (w.err ? '<div class="muted" style="max-width:260px;word-break:break-all">' + esc(w.err) + '</div>' : '')
            : '<span class="badge gray">待研判</span>');
        h += '<tr><td>第 ' + w.idx + '/' + w.total + ' 段</td>' +
          '<td class="num">' + w.msg_count + '</td><td class="num">' + w.chars + '</td>' +
          '<td class="muted" style="font-size:12px;white-space:nowrap">' + esc((w.start_ts || '').slice(0, 16)) + ' ~ ' + esc((w.end_ts || '').slice(5, 16)) + '</td>' +
          '<td>' + st + '</td>' +
          '<td><details><summary class="hint">展开查看（' + w.msg_count + ' 条）</summary><pre class="wtext">' + esc(w.text) + '</pre></details></td></tr>';
      }
      h += '</tbody></table></div>';
    }
    panel.innerHTML = h;
    panel.onclick = (ev) => {
      const btn = ev.target.closest('button[data-wact]');
      if (btn && btn.dataset.wact === 'rebuild') rebuildWindows(id);
    };
    panel.classList.remove('hidden');
  } catch (e) { toast(e.message, 'err'); }
}

async function openGroups(id) {
  const panel = $('#groupPanel');
  const wp = $('#winPanel');
  if (wp) wp.classList.add('hidden');
  state.currentGroup = '';
  try {
    const data = await api('/api/batches/' + id + '/groups');
    state.groups = data.groups || [];
    let h = '<h3>群组概况 · 批次 ' + esc(data.batch_name || ('#' + id)) + ' <span class="hint">按群组ID隔离统计，点击“成员”查看该群内各用户ID的独立数据</span></h3>';
    h += '<table class="tbl"><thead><tr><th>群组ID</th><th>群名称</th><th class="num">消息</th><th class="num">成员</th><th>时间范围</th><th class="num">窗口</th><th class="num">线索</th><th class="num">人员研判</th><th>操作</th></tr></thead><tbody>';
    for (const g of state.groups) {
      h += '<tr data-gid="' + esc(g.group_id) + '">' +
        '<td class="mono">' + esc(g.group_id) + '</td>' +
        '<td><b>' + esc(g.group_name) + '</b></td>' +
        '<td class="num">' + g.msgs + '</td><td class="num">' + g.speakers + '</td>' +
        '<td class="muted" style="font-size:12px;white-space:nowrap">' + esc((g.first_ts || '').slice(0, 16)) + ' ~ ' + esc((g.last_ts || '').slice(5, 16)) + '</td>' +
        '<td class="num">' + g.wins + '</td>' +
        '<td class="num">' + g.findings + (g.high ? ' <span class="badge red">高危 ' + g.high + '</span>' : '') + '</td>' +
        '<td class="num">' + g.reports + '</td>' +
        '<td class="acts"><button class="btn sm" data-gact="members">成员</button>' +
        '<button class="btn sm" data-gact="leads">看线索</button></td></tr>';
    }
    h += '</tbody></table><div id="membersBox"></div>';
    panel.innerHTML = h;
    panel.classList.remove('hidden');
    panel.onclick = (ev) => {
      const gbtn = ev.target.closest('button[data-gact]');
      if (gbtn) {
        const gid = gbtn.closest('tr').dataset.gid;
        if (gbtn.dataset.gact === 'members') { loadMembers(id, gid); return; }
        if (gbtn.dataset.gact === 'leads') { gotoLead(id, gid, '', false); return; }
      }
      const mbtn = ev.target.closest('button[data-mact]');
      if (mbtn) {
        const row = mbtn.closest('tr');
        gotoLead(id, row.dataset.gid, row.dataset.uid, mbtn.dataset.mact === 'report');
      }
    };
  } catch (e) { toast(e.message, 'err'); }
}

async function loadMembers(batchId, groupId, keepOpen) {
  const box = $('#membersBox');
  if (!box) return;
  if (!keepOpen && state.currentGroup === groupId) {
    state.currentGroup = '';
    box.innerHTML = '';
    return;
  }
  state.currentGroup = groupId;
  try {
    const data = await api('/api/batches/' + batchId + '/members?group_id=' + encodeURIComponent(groupId));
    const members = data.members || [];
    let h = '<div class="members-box"><h4>群「' + esc(data.group_name) + '」<span class="mono">' + esc(groupId) + '</span> 成员（按用户ID分别统计）</h4>' +
      '<table class="tbl"><thead><tr><th>用户ID</th><th>发送人</th><th>关联手机</th><th>所属区域</th><th class="num">消息</th><th class="num">窗口</th><th class="num">线索(高危)</th><th class="num">人员研判</th><th>操作</th></tr></thead><tbody>';
    for (const m of members) {
      h += '<tr data-gid="' + esc(groupId) + '" data-uid="' + esc(m.user_id) + '">' +
        '<td class="mono">' + esc(m.user_id) + '</td><td><b>' + esc(m.sender) + '</b></td>' +
        '<td>' + esc(m.phone || '-') + '</td><td>' + esc(m.region || '-') + '</td>' +
        '<td class="num">' + m.msgs + '</td><td class="num">' + m.wins + '</td>' +
        '<td class="num">' + m.findings + (m.high ? ' <span class="badge red">高危 ' + m.high + '</span>' : '') + '</td>' +
        '<td class="num">' + (m.has_report ? '<span class="badge green">已生成</span>' : '<span class="badge gray">未生成</span>') + '</td>' +
        '<td class="acts"><button class="btn sm" data-mact="leads">看线索</button>' +
        (m.findings ? '<button class="btn sm" data-mact="report">人员研判</button>' : '') + '</td></tr>';
    }
    h += '</tbody></table></div>';
    box.innerHTML = h;
  } catch (e) { toast(e.message, 'err'); }
}

async function gotoLead(batchId, groupId, userId, doReport) {
  state.batchId = batchId;
  fillBatchSelects();
  $('#leadBatch').value = String(batchId);
  $('#leadLabel').value = '';
  $('#leadReview').value = '';
  state.leadSeverity = '';
  state.leadEvIssue = false;
  await fillGroupSelect($('#leadGroup'), batchId, groupId || '');
  await fillUserSelect($('#leadUser'), batchId, $('#leadGroup').value, userId || '');
  switchTab('lead');
  await loadFindings();
  await loadUserReport();
  if (doReport) setTimeout(() => genUserReport(), 250);
}

async function deleteBatch(id) {
  const b = state.batches.find((x) => x.id === id);
  if (!confirm('删除批次 #' + id + '「' + (b ? b.name : '') + '」将一并删除其消息、窗口、线索与人员研判数据，不可恢复。确定删除？')) return;
  const leadGone = $('#leadBatch').value === String(id) || state.batchId === id;
  const searchGone = $('#searchBatch').value === String(id);
  try {
    await post('/api/batches/' + id + '/delete', {});
    toast('已删除批次 #' + id, 'ok');
    if (state.batchId === id) state.batchId = 0;
    await refreshState();
    renderBatches();
    // 同步两个页面：批次下拉由 fillBatchSelects 重建；若正在看被删批次则重载内容
    if (leadGone) { $('#leadLabel').value = ''; $('#leadRegion').value = ''; state.leadSeverity = ''; state.leadEvIssue = false; await enterLead(false); }
    if (searchGone) await enterSearch();
  } catch (e) { toast(e.message, 'err'); }
}

/* ============================== 任务进度 ============================== */
function renderJobBar() {
  const bar = $('#jobBar');
  const j = state.activeJob;
  if (!j) { bar.classList.add('hidden'); return; }
  bar.classList.remove('hidden');
  const running = j.status === 'running';
  const stopping = running && String(j.message || '').indexOf('停止中') === 0;
  const pct = j.total ? Math.round((j.done || 0) / j.total * 100) : (running ? 0 : 100);
  bar.className = 'jobbar' + (j.status === 'done' ? ' done' : (running || j.status === 'stopped' ? '' : ' err'));
  bar.innerHTML = '<div>' + (stopping ? '停止中' : (running ? '研判中' : (j.status === 'done' ? '研判完成' : (j.status === 'stopped' ? '已停止' : '任务异常')))) + '：' +
    esc(j.message || '') + '（' + (j.done || 0) + '/' + (j.total || 0) + '）</div>' +
    (running ? '<div class="bar"><i style="width:' + pct + '%"></i></div>' : '');
}

async function startAnalyze(id) {
  try {
    const r = await post('/api/analyze', { batch_id: id, provider: $('#providerSel').value, force: $('#forceChk').checked });
    if (!r.job_id) { toast(r.message || '没有需要研判的窗口', 'warn'); return; }
    state.activeJob = { id: r.job_id, batch_id: id, total: r.total, done: 0, status: 'running', message: '准备中' };
    renderJobBar();
    renderBatches();
    pollJob(r.job_id);
    toast('开始研判，共 ' + r.total + ' 个窗口', 'ok');
    $('#forceChk').checked = false;
  } catch (e) { toast(e.message, 'err'); }
}

async function stopAnalyze(id) {
  try {
    const r = await post('/api/analyze/stop', { batch_id: id });
    toast(r.message || '已发送停止指令', 'ok');
    const btn = document.querySelector('#batchesBox tr[data-id="' + id + '"] button[data-act="stop"]');
    if (btn) { btn.disabled = true; btn.textContent = '停止中…'; }
  } catch (e) { toast(e.message, 'err'); }
}

function pollJob(id) {
  clearInterval(state.jobTimer);
  state.jobTimer = setInterval(async () => {
    try {
      const j = await api('/api/jobs/' + id);
      state.activeJob = j;
      renderJobBar();
      if (j.status !== 'running') {
        clearInterval(state.jobTimer);
        state.jobTimer = null;
        toast(j.message || '任务结束', j.status === 'done' ? 'ok' : (j.status === 'stopped' ? '' : 'warn'));
        await refreshState();
        state.activeJob = j;
        renderBatches();
        const wp = $('#winPanel');
        if (wp && !wp.classList.contains('hidden') && state.winBatchId) openWindows(state.winBatchId);
        else if (state.batchId && j.status !== 'stopped') openGroups(state.batchId);
        if ($('#tab-lead').classList.contains('on')) { await enterLead(true); }
      }
    } catch (e) { clearInterval(state.jobTimer); state.jobTimer = null; }
  }, 1200);
}

/* ============================== 线索工作台 ============================== */
function fillBatchSelects() {
  const opts = state.batches.map((b) => '<option value="' + b.id + '">#' + b.id + ' ' + esc(b.name) + '（' + b.msg_count + ' 条）</option>').join('');
  for (const id of ['#leadBatch', '#searchBatch']) {
    const sel = $(id);
    if (!sel) continue;
    const cur = sel.value;
    sel.innerHTML = opts || '<option value="">暂无批次</option>';
    const want = cur && state.batches.some((b) => String(b.id) === cur) ? cur : (state.batchId ? String(state.batchId) : '');
    if (want) sel.value = want;
  }
}

async function fillGroupSelect(sel, batchId, prefer, label, userId) {
  let groups = [];
  try {
    const p = new URLSearchParams();
    if (label) p.set('label', label);
    if (userId) p.set('user_id', userId);  // 先选成员时只列出该成员所在的群组
    const q = p.toString();
    const data = await api('/api/batches/' + batchId + '/groups' + (q ? '?' + q : ''));
    groups = data.groups || [];
  } catch (e) { groups = []; }
  const cur = prefer !== undefined ? prefer : sel.value;
  sel.innerHTML = '<option value="">全部群组</option>' + groups.map((g) =>
    '<option value="' + esc(g.group_id) + '">' + esc(g.group_name) + '（' + esc(g.group_id) + '｜' + g.msgs + ' 条｜线索 ' + g.findings + '）</option>').join('');
  sel.value = cur && groups.some((g) => g.group_id === cur) ? cur : '';
  if (sel._comboSync) sel._comboSync();  // 同步可检索下拉框显示
  return groups;
}

/* 把原生 select 包装成“可输入检索的下拉框”：隐藏 select 仅作值与选项载体，视觉上是单个控件；
   点击展开全部选项，直接输入群组号/群名或成员ID/成员名即时过滤，↑↓选择、回车确认、Esc 关闭并还原。 */
function makeSearchableSelect(sel) {
  if (!sel || sel._combo) return;
  const isUser = sel.id === 'leadUser' || sel.id === 'searchUser';
  const placeholder = isUser ? '全部成员' : '全部群组';
  const emptyText = isUser ? '无匹配成员' : '无匹配群组';
  const what = isUser ? '成员ID或成员名' : '群组号或群名';
  sel.classList.add('combo-native');
  const wrap = document.createElement('span');
  wrap.className = 'combo';
  const inp = document.createElement('input');
  inp.type = 'text';
  inp.className = 'combo-input';
  inp.autocomplete = 'off';
  inp.placeholder = placeholder;
  inp.title = '点击展开下拉，直接输入' + what + '检索，回车选中，Esc 关闭';
  const caret = document.createElement('span');
  caret.className = 'combo-caret';
  caret.textContent = '▾';
  const list = document.createElement('div');
  list.className = 'combo-list hidden';
  wrap.append(inp, caret, list);
  sel.after(wrap);

  let items = [];
  let active = -1;
  let typing = false;

  const sync = () => {
    const opt = sel.options[sel.selectedIndex];
    inp.value = opt ? opt.textContent : '';
    inp.disabled = !!sel.disabled;
    if (sel.disabled) close(false);
  };
  const close = (restore) => {
    list.classList.add('hidden');
    active = -1;
    typing = false;
    if (restore) sync();
  };
  const highlight = () => {
    $$('.combo-item', list).forEach((el, i) => el.classList.toggle('active', i === active));
    const el = list.querySelector('.combo-item.active');
    if (el) el.scrollIntoView({ block: 'nearest' });
  };
  const render = (query) => {
    const q = (query || '').trim().toLowerCase();
    items = Array.from(sel.options).filter((o) => !o.disabled).filter((o) =>
      !q || o.textContent.toLowerCase().includes(q)).map((o) => ({ value: o.value, label: o.textContent }));
    active = items.length ? 0 : -1;
    list.innerHTML = items.length
      ? items.map((it, i) => '<div class="combo-item' + (i === active ? ' active' : '') + '" data-i="' + i + '">' + esc(it.label) + '</div>').join('')
      : '<div class="combo-empty">' + emptyText + '</div>';
    list.classList.remove('hidden');
  };
  const open = () => { if (sel.disabled) return; typing = false; render(''); inp.select(); };
  const choose = (it) => {
    sel.value = it.value;
    sync();
    close(false);
    sel.dispatchEvent(new Event('change'));
  };

  inp.addEventListener('focus', open);
  inp.addEventListener('click', () => { if (list.classList.contains('hidden')) open(); });
  inp.addEventListener('input', () => { typing = true; render(inp.value); });
  inp.addEventListener('keydown', (ev) => {
    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      if (list.classList.contains('hidden')) { render(''); return; }
      active = Math.min(active + 1, items.length - 1);
      highlight();
    } else if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      active = Math.max(active - 1, 0);
      highlight();
    } else if (ev.key === 'Enter') {
      ev.preventDefault();
      if (!items.length) return;
      const q = inp.value.trim().toLowerCase();
      const exact = typing ? items.find((it) => String(it.value).toLowerCase() === q) : null;
      choose(exact || items[active >= 0 ? active : 0]);
    } else if (ev.key === 'Escape') {
      ev.preventDefault();
      close(true);
      inp.blur();
    }
  });
  list.addEventListener('mousedown', (ev) => {
    ev.preventDefault(); // 保持输入框焦点，避免先触发 blur 关闭
    const el = ev.target.closest('.combo-item');
    if (!el) return;
    choose(items[Number(el.dataset.i)]);
  });
  wrap.addEventListener('click', (ev) => {
    if (ev.target === caret) { inp.focus(); if (list.classList.contains('hidden')) open(); }
  });
  document.addEventListener('mousedown', (ev) => {
    if (!wrap.contains(ev.target)) close(true);
  });
  inp.addEventListener('blur', () => {
    setTimeout(() => { if (document.activeElement !== inp) close(true); }, 150);
  });

  sel._combo = wrap;
  sel._comboSync = sync;
  sync();
}

async function fillUserSelect(sel, batchId, groupId, prefer) {
  if (!sel) return;
  if (!batchId) {
    sel.innerHTML = '<option value="">全部成员</option>';
    sel.disabled = true;
    if (sel._comboSync) sel._comboSync();
    return;
  }
  let members = [];
  try {
    // 未选群组时列出整个批次的成员；选了群组则只列该群组成员
    const data = await api('/api/batches/' + batchId + '/members' + (groupId ? '?group_id=' + encodeURIComponent(groupId) : ''));
    members = data.members || [];
  } catch (e) { members = []; }
  sel.disabled = false;
  sel.innerHTML = '<option value="">全部成员</option>' + members.map((m) =>
    '<option value="' + esc(m.user_id) + '">' + esc(m.sender) + '（' + esc(m.user_id) + '｜' + m.msgs + ' 条｜线索 ' + m.findings + '）</option>').join('');
  sel.value = prefer && members.some((m) => m.user_id === prefer) ? prefer : '';
  if (sel._comboSync) sel._comboSync();  // 同步可检索下拉框显示
}

async function enterLead(keepGroup) {
  fillBatchSelects();
  const sel = $('#leadBatch');
  let bid = sel.value || (state.batches[0] && String(state.batches[0].id));
  if (!bid) {
    $('#leadStats').innerHTML = '';
    $('#findingsBox').innerHTML = '<div class="card"><div class="empty">还没有批次，请先到“数据导入”导入聊天记录。</div></div>';
    $('#userReportBox').textContent = '尚未选择群组与成员。';
    return;
  }
  state.batchId = Number(bid);
  sel.value = bid;
  // 保留当前选中的群组与成员（切换批次时会由 change 事件重置）
  const preferG = keepGroup === false ? '' : $('#leadGroup').value;
  const preferU = keepGroup === false ? '' : $('#leadUser').value;
  await fillGroupSelect($('#leadGroup'), bid, preferG, $('#leadLabel').value, preferU);
  await fillUserSelect($('#leadUser'), bid, $('#leadGroup').value, preferU);
  await loadFindings();
  await loadUserReport();
}

function updateLeadLabelOptions(labelsUsed) {
  const sel = $('#leadLabel');
  const cur = sel.value;
  if (labelsUsed) {
    sel.innerHTML = '<option value="">全部标签</option>' + labelsUsed.map((x) =>
      '<option value="' + esc(x.label) + '">' + esc(x.label) + '（' + x.count + '）</option>').join('');
    if (cur && !Array.from(sel.options).some((o) => o.value === cur)) {
      sel.insertAdjacentHTML('beforeend', '<option value="' + esc(cur) + '">' + esc(cur) + '</option>');
    }
  }
  if (cur) sel.value = cur;
}

function updateLeadRegionOptions(regions) {
  const sel = $('#leadRegion');
  const cur = sel.value;
  sel.innerHTML = '<option value="">全部区域</option>' + (regions || []).map((x) =>
    '<option value="' + esc(x) + '">' + esc(x) + '</option>').join('');
  // 当前选中区域在新范围内不存在时保留为无计数选项，避免筛选条件被静默丢弃
  if (cur && !Array.from(sel.options).some((o) => o.value === cur)) {
    sel.insertAdjacentHTML('beforeend', '<option value="' + esc(cur) + '">' + esc(cur) + '</option>');
  }
  if (cur) sel.value = cur;
}

async function loadFindings() {
  const bid = $('#leadBatch').value;
  if (!bid) return;
  const p = new URLSearchParams({ batch_id: bid });
  if ($('#leadGroup').value) p.set('group_id', $('#leadGroup').value);
  if ($('#leadUser').value) p.set('user_id', $('#leadUser').value);
  if ($('#leadLabel').value) p.set('label', $('#leadLabel').value);
  if ($('#leadRegion').value) p.set('region', $('#leadRegion').value);
  if ($('#leadReview').value) p.set('review', $('#leadReview').value);
  if (state.leadSeverity) p.set('severity', state.leadSeverity);
  if (state.leadEvIssue) p.set('ev_issue', '1');
  try {
    const data = await api('/api/findings?' + p.toString());
    state.findings = data.items || [];
    state.merged = data.merged || [];
    renderStats(data.stats || {});
    updateLeadLabelOptions(data.labels_used || []);
    updateLeadRegionOptions(data.regions_used || []);
    renderFindings();
  } catch (e) { toast(e.message, 'err'); }
}

function renderStats(s) {
  const rv = $('#leadReview').value;
  const item = (n, label, cls, key, active) =>
    '<button type="button" class="stat clickable ' + (cls || '') + (active ? ' active' : '') + '" data-stat="' + key + '" title="点击按“' + label + '”筛选下方线索">' +
    '<div class="n">' + (n || 0) + '</div><div class="l">' + label + '</div></button>';
  $('#leadStats').innerHTML =
    item(s.total, '线索总数', '', 'total', !rv && !state.leadSeverity && !state.leadEvIssue) +
    item(s.high, '高危线索', 'red', 'high', state.leadSeverity === '高') +
    item(s.unreviewed, '未审核', 'amber', 'unreviewed', rv === 'none') +
    item(s.confirmed, '已确认线索', 'green', 'confirmed', rv === 'confirmed') +
    item(s.false_cnt, '已排除误报', '', 'false_cnt', rv === 'false') +
    item(s.ev_issue, '证据存疑', '', 'ev_issue', state.leadEvIssue);
}

async function onStatCardClick(ev) {
  const el = ev.target.closest('.stat[data-stat]');
  if (!el) return;
  const rv = $('#leadReview');
  const k = el.dataset.stat;
  if (k === 'total') { rv.value = ''; state.leadSeverity = ''; state.leadEvIssue = false; }
  if (k === 'high') state.leadSeverity = state.leadSeverity === '高' ? '' : '高';
  if (k === 'unreviewed') rv.value = rv.value === 'none' ? '' : 'none';
  if (k === 'confirmed') rv.value = rv.value === 'confirmed' ? '' : 'confirmed';
  if (k === 'false_cnt') rv.value = rv.value === 'false' ? '' : 'false';
  if (k === 'ev_issue') state.leadEvIssue = !state.leadEvIssue;
  if (!$('#leadBatch').value) return;
  await loadFindings();
}

function reviewBadge(f) {
  if (f.review === 'confirmed') return '<span class="badge green">已确认</span>';
  if (f.review === 'false') return '<span class="badge gray">已排除</span>';
  if (f.review === 'pending') return '<span class="badge amber">待查</span>';
  return '<span class="badge blue">未审核</span>';
}

function sevText(s) { return s === '高' ? '高危' : (s === '低' ? '低风险' : '中风险'); }

function findingCard(f) {
  const ev = (f.evidence || [])[0];
  let h = '<div class="fcard sev-' + esc(f.severity) + '" data-id="' + f.id + '">';
  h += '<div class="fcard-top">' +
    '<span class="badge ' + (f.severity === '高' ? 'red' : (f.severity === '中' ? 'amber' : 'gray')) + '">' + sevText(f.severity) + '</span>' +
    '<span class="lab">' + esc(f.label) + '</span>' +
    (f.sub_label ? '<span class="sub">' + esc(f.sub_label) + '</span>' : '') +
    '<span class="conf">置信度 ' + Number(f.confidence || 0).toFixed(2) + '</span>' +
    '<span class="spacer"></span>' + (f.evidence_ok === 0 ? '<span class="badge amber">证据存疑</span> ' : '') + reviewBadge(f) +
    '<span class="badge gray" title="生成该线索的模型">' + esc(f.model || '-') + '</span></div>';
  h += '<div class="fwho">群组 <b>' + esc(f.group_name) + '</b> <span class="mono">' + esc(f.group_id) + '</span>　·　成员 <b>' + esc(f.sender) + '</b> <span class="mono">' + esc(f.user_id) + '</span>' +
    (f.phone ? '　·　手机 <span class="mono">' + esc(f.phone) + '</span>' : '') +
    (f.region ? '　·　区域 ' + esc(f.region) : '') + '</div>';
  h += '<div class="fsummary">' + esc(f.summary) + '</div>';
  if (ev) {
    h += '<div class="fquote"><span class="mid">#' + ev.msg_id + '</span><span class="who">' + esc(ev.sender || '') + '：</span>' +
      esc(ev.quote) + (ev.fuzzy ? '<span class="fuzzy">近似引用</span>' : '<span class="ok">✓ 原文已核</span>') + '</div>';
  }
  h += '<div class="factions">' +
    '<button class="btn sm" data-act="detail">查看详情</button>' +
    '<button class="btn sm okbtn" data-act="confirm">确认线索</button>' +
    '<button class="btn sm danger" data-act="false">误报</button>' +
    '<button class="btn sm" data-act="pending">待查</button>' +
    '</div></div>';
  return h;
}

function mergedClueCard(c) {
  const ev = (c.evidence || [])[0];
  let h = '<div class="mclue sev-' + esc(c.severity) + '">';
  h += '<div class="fcard-top">' +
    '<span class="badge ' + (c.severity === '高' ? 'red' : (c.severity === '中' ? 'amber' : 'gray')) + '">' + sevText(c.severity) + '</span>' +
    '<span class="lab">' + esc(c.label) + '</span>' +
    (c.sub_label ? '<span class="sub">' + esc(c.sub_label) + '</span>' : '') +
    '<span class="conf">合并置信度 ' + Number(c.confidence || 0).toFixed(2) + ' · 合并 ' + (c.count || 0) + ' 条</span>' +
    '<span class="spacer"></span>' +
    (c.evidence_ok === 0 ? '<span class="badge amber">证据存疑</span> ' : '') + reviewBadge(c) +
    '<span class="badge gray" title="生成该线索的模型">' + esc(c.model || '-') + '</span></div>';
  h += '<div class="fsummary">' + esc(c.summary) + '</div>';
  if (ev) {
    h += '<div class="fquote"><span class="mid">#' + ev.msg_id + '</span><span class="who">' + esc(ev.sender || '') + '：</span>' +
      esc(ev.quote) + (ev.fuzzy ? '<span class="fuzzy">近似引用</span>' : '<span class="ok">✓ 原文已核</span>') + '</div>';
    if ((c.evidence || []).length > 1) h += '<div class="fwho">共 ' + c.evidence.length + ' 条证据</div>';
  }
  const children = c.children || [];
  h += '<details class="rawchildren"><summary>原始线索 ' + children.length + ' 条（逐条复核）</summary>' +
    children.map(findingCard).join('') + '</details>';
  h += '</div>';
  return h;
}

function userGroupCard(g) {
  let h = '<div class="ugroup" data-gid="' + esc(g.group_id) + '" data-uid="' + esc(g.user_id) + '">';
  h += '<div class="uhead">' +
    '<div class="fwho">群组 <b>' + esc(g.group_name) + '</b> <span class="mono">' + esc(g.group_id) + '</span>　·　成员 <b>' + esc(g.sender) + '</b> <span class="mono">' + esc(g.user_id) + '</span>' +
      (g.phone ? '　·　手机 <span class="mono">' + esc(g.phone) + '</span>' : '') +
      (g.region ? '　·　区域 ' + esc(g.region) : '') + '</div>' +
    '<div class="utags">' + (g.labels || []).map((x) => '<span class="badge blue">' + esc(x) + '</span>').join('') + '</div>' +
    '<div class="uside">合并线索 ' + (g.clues || []).length + ' 条 / 原始 ' + (g.raw_count || 0) + ' 条 ' + reviewBadge({ review: g.review }) + '</div>' +
    '</div>';
  h += (g.clues || []).map(mergedClueCard).join('');
  h += '</div>';
  return h;
}

function renderFindings() {
  const box = $('#findingsBox');
  if (!state.merged.length) {
    const hasFilter = $('#leadGroup').value || $('#leadLabel').value || $('#leadReview').value ||
      $('#leadRegion').value || state.leadSeverity || state.leadEvIssue;
    box.innerHTML = '<div class="card"><div class="empty">' +
      (hasFilter ? '当前筛选条件下没有线索，试试切换筛选或刷新。' : '该批次还没有线索。请先到“数据导入”完成研判；若已研判仍未发现线索，说明未命中风险特征。') +
      '</div></div>';
    return;
  }
  box.innerHTML = state.merged.map(userGroupCard).join('');
}

async function reviewFinding(id, review, note) {
  try {
    await post('/api/findings/' + id + '/review', { review: review, note: note || '' });
    toast('已标记', 'ok');
    await loadFindings();
    if (!$('#overlay').classList.contains('hidden') && state.modalFinding === id) {
      await openDetail(id);
    }
  } catch (e) { toast(e.message, 'err'); }
}

/* ============================== 线索详情 ============================== */
function markQuote(content, quote) {
  const text = String(content || '');
  if (!quote) return esc(text).replace(/\n/g, '<br>');
  const idx = text.indexOf(quote);
  if (idx < 0) return esc(text).replace(/\n/g, '<br>');
  return esc(text.slice(0, idx)) + '<mark>' + esc(text.slice(idx, idx + quote.length)) + '</mark>' +
    esc(text.slice(idx + quote.length)).replace(/\n/g, '<br>');
}

async function openDetail(id) {
  try {
    const data = await api('/api/findings/' + id + '/context');
    state.modalFinding = id;
    renderDetail(data);
    $('#overlay').classList.remove('hidden');
  } catch (e) { toast(e.message, 'err'); }
}

function renderDetail(data) {
  const f = data.finding;
  const w = data.window;
  const evByMsg = {};
  for (const e of (f.evidence || [])) evByMsg[e.msg_id] = e;

  $('#modalTitle').innerHTML = '<span class="badge ' + (f.severity === '高' ? 'red' : (f.severity === '中' ? 'amber' : 'gray')) + '">' + sevText(f.severity) + '</span>' +
    esc(f.label) + (f.sub_label ? ' · ' + esc(f.sub_label) : '') +
    (w ? ' <span class="hint">群「' + esc(w.group_name) + '」<span class="mono">' + esc(w.group_id) + '</span>' +
      (w.user_id ? ' · 成员 ' + esc(w.sender) + ' <span class="mono">' + esc(w.user_id) + '</span>' : '') +
      ' · 第 ' + w.idx + '/' + w.total + ' 段</span>' : '');

  const el = f.elements || {};
  let h = '<div class="detail-sec"><h4>线索概要</h4><div class="kv">' +
    '<div class="k">所属群组</div><div>' + esc(f.group_name) + ' <span class="mono">' + esc(f.group_id) + '</span></div>' +
    '<div class="k">分析对象</div><div>' + esc(f.sender) + ' <span class="mono">' + esc(f.user_id) + '</span>（仅统计该用户在本群的发言）</div>' +
    '<div class="k">关联手机</div><div>' + esc((data.user && data.user.phone) || '-') + '</div>' +
    '<div class="k">所属区域</div><div>' + esc((data.user && data.user.region) || '-') + '</div>' +
    '<div class="k">摘要</div><div>' + esc(f.summary) + '</div>' +
    '<div class="k">判断依据</div><div>' + esc(f.reason || '-') + '</div>' +
    '<div class="k">置信度</div><div>' + Number(f.confidence || 0).toFixed(2) + '（模型自评，仅供参考）</div>' +
    '<div class="k">生成模型</div><div>' + esc(f.model || '-') + ' · ' + esc(f.created_at || '') + '</div>' +
    '<div class="k">审核状态</div><div>' + reviewBadge(f) + (f.review_note ? ' ' + esc(f.review_note) : '') + '</div>' +
    '</div></div>';

  h += '<div class="detail-sec"><h4>行为要素（模型初判）</h4><div class="kv">' +
    '<div class="k">涉及主体</div><div>' + esc(el.subject || '-') + '</div>' +
    '<div class="k">行为方式</div><div>' + esc(el.conduct || '-') + '</div>' +
    '<div class="k">指向对象</div><div>' + esc(el.object || '-') + '</div>' +
    '<div class="k">手法</div><div>' + esc(el.modus || '-') + '</div>' +
    '</div></div>';

  h += '<div class="detail-sec"><h4>证据引用（' + (f.evidence || []).length + ' 条）</h4>';
  for (const e of (f.evidence || [])) {
    h += '<div class="fquote"><span class="mid">#' + e.msg_id + '</span><span class="who">' + esc(e.time || '') + ' ' + esc(e.sender || '') + '：</span>' +
      esc(e.quote) + (e.fuzzy ? '<span class="fuzzy">近似引用，建议人工比对</span>' : '<span class="ok">✓ 原文已核</span>') + '</div>';
  }
  h += '</div>';

  if ((f.roles || []).length) {
    h += '<div class="detail-sec"><h4>角色初判</h4><div>';
    h += f.roles.map((r) => '<span class="badge blue" style="margin:0 6px 4px 0">' + esc(r.name) + '：' + esc(r.role) + '</span>').join('');
    h += '</div></div>';
  }
  if ((f.legal_refs || []).length) {
    h += '<div class="detail-sec"><h4>可能涉及法条（参考）</h4><div>' + esc(f.legal_refs.join('；')) + '</div></div>';
  }
  if ((f.next_steps || []).length) {
    h += '<div class="detail-sec"><h4>核查建议</h4><ul style="margin:0 0 0 18px;padding:0">' +
      f.next_steps.map((s) => '<li>' + esc(s) + '</li>').join('') + '</ul></div>';
  }

  h += '<div class="detail-sec"><h4>原文对照（高亮为证据所在消息，可核对上下文）</h4>';
  if (!data.messages || !data.messages.length) {
    h += '<div class="muted">未找到窗口原文。</div>';
  } else {
    h += '<div style="max-height:420px;overflow:auto;border:1px solid var(--line);border-radius:8px;padding:8px;background:#fbfcfd">';
    for (const m of data.messages) {
      const e = evByMsg[m.id];
      const cls = 'msg' + (e ? ' hl' : '');
      h += '<div class="' + cls + '"><span class="mid">#' + m.id + '</span><span class="mhead">' + esc((m.ts || '').slice(5, 16)) + '</span>' +
        '<span class="sender">' + esc(m.sender) + '</span>' + (e ? markQuote(m.content, e.quote) : esc(m.content).replace(/\n/g, '<br>')) +
        (m.entities || []).map((x) => '<span class="ent">' + esc(x[0]) + ' ' + esc(x[1]) + '</span>').join('') + '</div>';
    }
    h += '</div></div>';
  }

  h += '<div class="detail-sec"><h4>人工审核</h4><div class="review-box">' +
    '<textarea id="reviewNote" placeholder="审核意见（可选）：例如“已核对原文，待核实账号身份”">' + esc(f.review_note || '') + '</textarea><br>' +
    '<button class="btn okbtn" data-rv="confirmed">确认线索</button>' +
    '<button class="btn danger" data-rv="false">误报</button>' +
    '<button class="btn" data-rv="pending">待查</button>' +
    '<button class="btn" data-rv="">清除标记</button>' +
    '</div><div class="hint" style="margin-top:6px">模型结果仅作为线索参考，须由办案人员核对原文后作出判断。</div></div>';

  $('#modalBody').innerHTML = h;
}

/* ============================== 原文检索 ============================== */
async function enterSearch() {
  fillBatchSelects();
  const sel = $('#searchBatch');
  const bid = sel.value || (state.batches[0] && String(state.batches[0].id));
  if (!bid) {
    $('#messagesBox').innerHTML = '<div class="empty">还没有批次，请先导入数据。</div>';
    $('#entityBox').textContent = '暂无数据';
    return;
  }
  sel.value = bid;
  const preferG = $('#searchGroup').value;
  const preferU = $('#searchUser').value;
  await fillGroupSelect($('#searchGroup'), bid, preferG, undefined, preferU);
  await fillUserSelect($('#searchUser'), bid, $('#searchGroup').value, preferU);
  await loadEntities(bid);
  await runSearch(true);
}

async function loadEntities(bid) {
  const box = $('#entityBox');
  try {
    const p = new URLSearchParams({ batch_id: bid });
    if ($('#searchGroup').value) p.set('group_id', $('#searchGroup').value);
    if ($('#searchUser').value) p.set('user_id', $('#searchUser').value);
    const data = await api('/api/entities?' + p.toString());
    if (!data.types.length) { box.innerHTML = '<div class="muted">该批次未抽取到手机号、银行卡、链接等实体。</div>'; return; }
    let h = '';
    for (const t of data.types) {
      h += '<div style="margin-bottom:10px"><div style="font-size:12px;color:var(--sub);margin-bottom:4px">' + esc(t.type) + ' · 共 ' + t.total + ' 个</div><div>';
      for (const it of t.items) {
        h += '<button class="btn sm" style="margin:0 6px 6px 0" data-ent="' + esc(it.value) + '">' + esc(it.value) + ' <span class="muted">×' + it.count + '</span></button>';
      }
      h += '</div></div>';
    }
    box.innerHTML = h;
  } catch (e) { box.innerHTML = '<div class="muted">实体抽取失败：' + esc(e.message) + '</div>'; }
}

async function runSearch(reset) {
  const bid = $('#searchBatch').value;
  if (!bid) return;
  if (reset) { state.searchOffset = 0; state.searchKey = $('#searchQ').value.trim(); }
  const p = new URLSearchParams({ batch_id: bid, limit: '80', offset: String(state.searchOffset) });
  if ($('#searchGroup').value) p.set('group_id', $('#searchGroup').value);
  if ($('#searchUser').value) p.set('user_id', $('#searchUser').value);
  if (state.searchKey) p.set('q', state.searchKey);
  try {
    const data = await api('/api/messages?' + p.toString());
    const box = $('#messagesBox');
    $('#searchStat').textContent = '共 ' + data.total + ' 条' + (state.searchKey ? '，关键词“' + state.searchKey + '”' : '') + '，已显示 ' + (state.searchOffset + data.items.length) + ' 条';
    const html = data.items.map((m) => {
      const kv = state.searchKey;
      return '<div class="msg hit"><span class="mid">#' + m.id + '</span><span class="mhead">' + esc((m.ts || '').slice(0, 16)) + '</span>' +
        '<span class="badge gray" style="margin-right:6px">' + esc(m.group_name) + ' · ' + esc(m.group_id) + '</span>' +
        '<span class="sender">' + esc(m.sender) + '</span><span class="mono" style="margin-right:6px">' + esc(m.user_id) + '</span>' +
        (m.phone ? '<span class="badge gray" style="margin-right:4px">手机 ' + esc(m.phone) + '</span>' : '') +
        (m.region ? '<span class="badge gray" style="margin-right:4px">' + esc(m.region) + '</span>' : '') +
        highlight(m.content, kv) +
        (m.entities || []).map((x) => '<span class="ent">' + esc(x[0]) + ' ' + esc(x[1]) + '</span>').join('') + '</div>';
    }).join('');
    if (reset) box.innerHTML = html || '<div class="empty">没有匹配的消息。</div>';
    else box.insertAdjacentHTML('beforeend', html);
    state.searchOffset += data.items.length;
    $('#btnMoreMsgs').classList.toggle('hidden', state.searchOffset >= data.total);
  } catch (e) { toast(e.message, 'err'); }
}

function highlight(text, q) {
  const t = String(text == null ? '' : text);
  const plain = () => esc(t).replace(/\n/g, '<br>');
  if (!q) return plain();
  let re;
  try {
    re = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
  } catch (err) {
    return plain();
  }
  // 在原文上匹配、逐段转义，避免把 & 之类的实体从中间匹成两半
  let out = '', last = 0, m;
  while ((m = re.exec(t)) !== null) {
    out += esc(t.slice(last, m.index)) + '<mark>' + esc(m[0]) + '</mark>';
    last = m.index + m[0].length;
    if (!m[0]) re.lastIndex += 1;
  }
  return (out + esc(t.slice(last))).replace(/\n/g, '<br>');
}

/* ============================== 人员研判 ============================== */
function currentMember() {
  const bid = $('#leadBatch').value;
  const gid = $('#leadGroup').value;
  const uid = $('#leadUser').value;
  return { bid: bid, gid: gid, uid: uid };
}

async function loadUserReport() {
  const { bid, gid, uid } = currentMember();
  const box = $('#userReportBox');
  if (!bid || !gid || !uid) {
    box.className = 'report-box muted';
    box.textContent = gid ? '尚未选择成员。选定成员后可查看或生成该成员在本群的个人研判。' : '尚未选择群组与成员。';
    return;
  }
  try {
    const p = new URLSearchParams({ batch_id: bid, group_id: gid, user_id: uid });
    const data = await api('/api/user-report?' + p.toString());
    if (!data.report) {
      box.className = 'report-box muted';
      box.innerHTML = '该成员在本群尚未生成人员研判，点击右上角“生成人员研判”。';
      return;
    }
    renderUserReport(data.report, data.model, data.created_at, data);
  } catch (e) {
    box.className = 'report-box muted';
    box.textContent = '读取失败：' + e.message;
  }
}

function renderUserReport(r, model, at, mem) {
  const box = $('#userReportBox');
  box.className = 'report-box';
  const lvl = r.risk_level || '中';
  const stg = r.evidence_strength || '';
  let h = '<div style="margin-bottom:6px"><span class="badge ' + (lvl === '高' ? 'red' : (lvl === '中' ? 'amber' : 'gray')) + '">风险等级 ' + esc(lvl) + '</span>' +
    (r.role_guess ? ' <span class="badge blue">角色初判 ' + esc(r.role_guess) + '</span>' : '') +
    (stg ? ' <span class="badge gray">证据强度 ' + esc(stg) + '</span>' : '') +
    (model ? ' <span class="hint">' + esc(model) + ' · ' + esc(at || '') + '</span>' : '') + '</div>';
  if (mem && (mem.sender || mem.phone || mem.region)) {
    h += '<div class="hint" style="margin-bottom:6px">成员：' + esc(mem.sender || '') + ' <span class="mono">' + esc(mem.user_id || '') + '</span>' +
      (mem.phone ? ' · 关联手机 <span class="mono">' + esc(mem.phone) + '</span>' : '') +
      (mem.region ? ' · 所属区域 ' + esc(mem.region) : '') + '</div>';
  }
  h += '<div>' + esc(r.overview || '') + '</div>';
  if (r.behavior) h += '<h4>行为模式</h4><div>' + esc(r.behavior) + '</div>';
  if ((r.timeline || []).length) {
    h += '<h4>线索时间线</h4><ul>' + r.timeline.map((t) => '<li><span class="muted">' + esc((t.time || '').slice(0, 16)) + '</span> ' + esc(t.event || '') + '</li>').join('') + '</ul>';
  }
  if ((r.next_steps || []).length) {
    h += '<h4>下一步核查建议</h4><ul>' + r.next_steps.map((s) => '<li>' + esc(s) + '</li>').join('') + '</ul>';
  }
  if (r.limitations) h += '<div class="hint" style="margin-top:6px">局限说明：' + esc(r.limitations) + '</div>';
  box.innerHTML = h;
}

async function genUserReport() {
  const { bid, gid, uid } = currentMember();
  if (!bid) return;
  if (!gid) { toast('请先在“群组”下拉框中选择一个群组', 'warn'); return; }
  if (!uid) { toast('请先在“成员”下拉框中选择一位成员', 'warn'); return; }
  const btn = $('#btnUserReport');
  btn.disabled = true; btn.textContent = '生成中…';
  try {
    await post('/api/user-report', { batch_id: Number(bid), group_id: gid, user_id: uid, provider: $('#providerSel').value });
    toast('人员研判已生成', 'ok');
    await loadUserReport();
    openGroups(Number(bid));
  } catch (e) {
    toast(e.message, 'err');
    loadUserReport();
  } finally {
    btn.disabled = false; btn.textContent = '生成人员研判';
  }
}

/* ============================== 设置 ============================== */
function renderSettings() {
  if (!state.cfg) return;
  const cfg = state.cfg;
  $('#setMock').checked = !!cfg.mock;
  state.draftProviders = Object.entries(cfg.providers || {}).map(([k, p]) => ({
    key: k, label: p.label || k, base_url: p.base_url || '', model: p.model || '',
    api_style: p.api_style || 'openai', api_key: '',
    api_key_set: !!p.api_key_set,
  }));
  state.draftActive = cfg.active;
  const preset = $('#provPreset');
  if (preset) preset.innerHTML = PRESETS.map((p, i) => '<option value="' + i + '">' + esc(p.title) + '</option>').join('');
  renderProviderDraft();
  $('#setWindowChars').value = cfg.window_chars;
  $('#setConcurrency').value = cfg.concurrency;
  $('#setMaxTokens').value = cfg.max_tokens;
  $('#setTimeout').value = cfg.timeout;
  $('#setTemperature').value = cfg.temperature;
  $('#testResult').textContent = '';
}

function syncDraftFromDom() {
  $$('#providersBox .prov-card').forEach((card, i) => {
    const p = state.draftProviders[i];
    if (!p) return;
    $$('[data-pf]', card).forEach((el) => {
      const f = el.dataset.pf;
      if (f === 'api_key') { if (el.value.trim()) p.api_key = el.value.trim(); }
      else p[f] = (el.value || '').trim();
    });
  });
}

function renderProviderDraft() {
  const provs = state.draftProviders;
  const act = $('#setActive');
  act.innerHTML = provs.map((p) => '<option value="' + esc(p.key) + '">' + esc(p.label || p.key) + '（' + esc(p.key) + '）</option>').join('');
  if (!provs.some((p) => p.key === state.draftActive)) state.draftActive = provs.length ? provs[0].key : '';
  act.value = state.draftActive;

  let h = '';
  provs.forEach((p, i) => {
    const styles = [['openai', 'OpenAI 兼容'], ['anthropic', 'Anthropic 兼容']];
    h += '<div class="card prov-card" data-idx="' + i + '">' +
      '<h3>' + esc(p.label || p.key) + ' <span class="hint">标识 key：' + esc(p.key) + '</span>' +
      '<span style="flex:1"></span>' +
      (provs.length > 1 ? '<button class="btn sm danger" data-pact="del" data-idx="' + i + '">移除</button>' : '') + '</h3>' +
      '<div class="form-grid">' +
      '<label>显示名称<input type="text" data-pf="label" value="' + esc(p.label) + '" placeholder="如 腾讯混元 / 通义千问 / DeepSeek"></label>' +
      '<label>接口协议<select data-pf="api_style">' + styles.map((s) =>
        '<option value="' + s[0] + '"' + (p.api_style === s[0] ? ' selected' : '') + '>' + s[1] + '</option>').join('') + '</select></label>' +
      '<label>接口地址 base_url<input type="text" data-pf="base_url" value="' + esc(p.base_url) + '" placeholder="http://内网地址/v1"></label>' +
      '<label>模型名 model<input type="text" data-pf="model" value="' + esc(p.model) + '" placeholder="如 hunyuan-turbos-latest / qwen-plus"></label>' +
      '<label>API Key ' + (p.api_key_set ? '（已设置，留空表示不修改）' : '（未设置，可留空）') +
      '<input type="password" data-pf="api_key" value="" placeholder="' + (p.api_key_set ? '不修改请留空' : '') + '"></label>' +
      '</div></div>';
  });
  $('#providersBox').innerHTML = h;
}

function addProvider(preset) {
  syncDraftFromDom();
  const keys = new Set(state.draftProviders.map((p) => p.key));
  let base = preset.key || 'custom';
  let key = base;
  let n = 2;
  while (keys.has(key)) { key = base + n; n += 1; }
  state.draftProviders.push({
    key: key, label: preset.label || '自定义模型', base_url: preset.base_url || '',
    model: preset.model || '', api_style: preset.api_style || 'openai', api_key: '',
    api_key_set: false,
  });
  state.draftActive = key;
  renderProviderDraft();
  toast('已添加模型配置「' + key + '」，请填写后保存设置', 'ok');
}

async function saveSettings() {
  syncDraftFromDom();
  const providers = {};
  for (const p of state.draftProviders) {
    providers[p.key] = {
      label: p.label || p.key, base_url: p.base_url || '', model: p.model || '',
      api_style: p.api_style || 'openai',
    };
    if (p.api_key) providers[p.key].api_key = p.api_key;
  }
  const body = {
    mock: $('#setMock').checked,
    active: state.draftActive,
    providers: providers,
    window_chars: Number($('#setWindowChars').value),
    concurrency: Number($('#setConcurrency').value),
    max_tokens: Number($('#setMaxTokens').value),
    timeout: Number($('#setTimeout').value),
    temperature: Number($('#setTemperature').value),
  };
  try {
    const r = await post('/api/config', body);
    state.cfg = r.config;
    renderModeBadge(); renderProviderSel(state.cfg.active); renderSettings();
    toast('设置已保存', 'ok');
  } catch (e) { toast(e.message, 'err'); }
}

async function testConnection() {
  const el = $('#testResult');
  el.textContent = '正在测试…';
  syncDraftFromDom();
  const prov = state.draftActive || $('#setActive').value;
  const p = state.draftProviders.find((x) => x.key === prov);
  const cfg = p ? { label: p.label, base_url: p.base_url, model: p.model, api_style: p.api_style, api_key: p.api_key || '' } : null;
  try {
    const r = await post('/api/config/test', { provider: prov, provider_cfg: cfg, mock: false });
    el.textContent = '连接正常：' + r.provider + ' 响应 ' + r.ms + 'ms，回复「' + r.reply + '」';
  } catch (e) {
    el.textContent = '连接失败：' + e.message;
  }
}

/* ============================== 事件绑定 ============================== */
function bindEvents() {
  $('#tabs').addEventListener('click', (ev) => {
    const b = ev.target.closest('button[data-tab]');
    if (b) switchTab(b.dataset.tab);
  });

  const drop = $('#dropZone');
  const fi = $('#fileInput');
  drop.addEventListener('click', () => fi.click());
  fi.addEventListener('change', () => { if (fi.files && fi.files[0]) onFilePicked(fi.files[0]); });
  drop.addEventListener('dragover', (ev) => { ev.preventDefault(); drop.classList.add('drag'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('drag'));
  drop.addEventListener('drop', (ev) => {
    ev.preventDefault(); drop.classList.remove('drag');
    if (ev.dataTransfer.files && ev.dataTransfer.files[0]) onFilePicked(ev.dataTransfer.files[0]);
  });

  $('#batchesBox').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button[data-act]');
    if (!btn) return;
    const id = Number(btn.closest('tr').dataset.id);
    const act = btn.dataset.act;
    if (act === 'win') buildWindows(id);
    if (act === 'analyze') startAnalyze(id);
    if (act === 'groups') openGroups(id);
    if (act === 'wins') openWindows(id);
    if (act === 'rebuild') rebuildWindows(id);
    if (act === 'export') window.open('/api/export?batch_id=' + id, '_blank');
    if (act === 'del') deleteBatch(id);
    if (act === 'stop') stopAnalyze(id);
    if (act === 'leads') {
      state.batchId = id;
      switchTab('lead');
    }
  });

  $('#leadBatch').addEventListener('change', async () => {
    state.batchId = Number($('#leadBatch').value);
    $('#searchBatch').value = $('#leadBatch').value;
    $('#leadLabel').value = '';
    $('#leadRegion').value = '';
    state.leadSeverity = '';
    state.leadEvIssue = false;
    await fillGroupSelect($('#leadGroup'), $('#leadBatch').value, '');
    await fillUserSelect($('#leadUser'), $('#leadBatch').value, '', '');
    await loadFindings();
    await loadUserReport();
  });
  makeSearchableSelect($('#leadGroup'));
  makeSearchableSelect($('#leadUser'));
  makeSearchableSelect($('#searchGroup'));
  makeSearchableSelect($('#searchUser'));
  $('#leadGroup').addEventListener('change', async () => {
    await fillUserSelect($('#leadUser'), $('#leadBatch').value, $('#leadGroup').value, $('#leadUser').value);
    await loadFindings();
    await loadUserReport();
  });
  $('#leadUser').addEventListener('change', async () => {
    // 先选成员（未选群组或已选群组）：群组下拉按该成员所在群组联动过滤
    if ($('#leadBatch').value) {
      await fillGroupSelect($('#leadGroup'), $('#leadBatch').value, $('#leadGroup').value, $('#leadLabel').value, $('#leadUser').value);
    }
    await loadFindings();
    await loadUserReport();
  });
  $('#leadLabel').addEventListener('change', async () => {
    if (!$('#leadBatch').value) return;
    await fillGroupSelect($('#leadGroup'), $('#leadBatch').value, $('#leadGroup').value, $('#leadLabel').value, $('#leadUser').value);
    await fillUserSelect($('#leadUser'), $('#leadBatch').value, $('#leadGroup').value, $('#leadUser').value);
    await loadFindings();
    await loadUserReport();
  });
  $('#leadRegion').addEventListener('change', loadFindings);
  $('#leadReview').addEventListener('change', loadFindings);
  $('#leadStats').addEventListener('click', onStatCardClick);
  $('#btnReloadFindings').addEventListener('click', loadFindings);
  $('#btnExport').addEventListener('click', () => {
    const bid = $('#leadBatch').value;
    if (!bid) { toast('请先选择批次', 'warn'); return; }
    window.open('/api/export?batch_id=' + bid, '_blank');
  });
  $('#btnUserReport').addEventListener('click', genUserReport);

  $('#findingsBox').addEventListener('click', (ev) => {
    const card = ev.target.closest('.fcard');
    if (!card) return;
    const id = Number(card.dataset.id);
    const btn = ev.target.closest('button[data-act]');
    if (!btn) { openDetail(id); return; }
    const act = btn.dataset.act;
    if (act === 'detail') openDetail(id);
    if (act === 'confirm') reviewFinding(id, 'confirmed');
    if (act === 'false') reviewFinding(id, 'false');
    if (act === 'pending') reviewFinding(id, 'pending');
  });

  $('#modalClose').addEventListener('click', closeModal);
  $('#overlay').addEventListener('click', (ev) => { if (ev.target === $('#overlay')) closeModal(); });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closeModal(); });
  $('#modalBody').addEventListener('click', (ev) => {
    const b = ev.target.closest('button[data-rv]');
    if (!b || !state.modalFinding) return;
    const note = ($('#reviewNote') && $('#reviewNote').value) || '';
    reviewFinding(state.modalFinding, b.dataset.rv, note);
  });

  $('#searchBatch').addEventListener('change', async () => {
    state.batchId = Number($('#searchBatch').value);
    $('#leadBatch').value = $('#searchBatch').value;
    await fillGroupSelect($('#searchGroup'), $('#searchBatch').value, '');
    await fillUserSelect($('#searchUser'), $('#searchBatch').value, '', '');
    await loadEntities($('#searchBatch').value);
    await runSearch(true);
  });
  $('#searchGroup').addEventListener('change', async () => {
    await fillUserSelect($('#searchUser'), $('#searchBatch').value, $('#searchGroup').value, $('#searchUser').value);
    await loadEntities($('#searchBatch').value);
    await runSearch(true);
  });
  $('#searchUser').addEventListener('change', async () => {
    if ($('#searchBatch').value) {
      await fillGroupSelect($('#searchGroup'), $('#searchBatch').value, $('#searchGroup').value, undefined, $('#searchUser').value);
    }
    await loadEntities($('#searchBatch').value);
    await runSearch(true);
  });
  $('#searchQ').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') runSearch(true); });
  $('#btnSearch').addEventListener('click', () => runSearch(true));
  $('#btnMoreMsgs').addEventListener('click', () => runSearch(false));
  $('#entityBox').addEventListener('click', (ev) => {
    const b = ev.target.closest('button[data-ent]');
    if (!b) return;
    $('#searchQ').value = b.dataset.ent;
    runSearch(true);
  });

  const saveWinRule = async () => {
    const wc = Number($('#setWindowChars').value);
    const cc = Number($('#setConcurrency').value);
    try {
      const r = await post('/api/config', { window_chars: wc, concurrency: cc });
      state.cfg = r.config;
      renderSettings();
      toast('窗口规则已保存：单群聊窗口字符数 ' + r.config.window_chars + '，全局并发模型请求数 ' + r.config.concurrency, 'ok');
    } catch (e) { toast(e.message, 'err'); renderSettings(); }
  };
  $('#setWindowChars').addEventListener('change', saveWinRule);
  $('#setConcurrency').addEventListener('change', saveWinRule);

  $('#btnSaveCfg').addEventListener('click', saveSettings);
  $('#btnTestCfg').addEventListener('click', testConnection);
  $('#setActive').addEventListener('change', () => { state.draftActive = $('#setActive').value; });
  $('#btnAddPreset').addEventListener('click', () => {
    const i = Number($('#provPreset').value || 0);
    addProvider(PRESETS[i] || PRESETS[PRESETS.length - 1]);
  });
  $('#btnAddBlank').addEventListener('click', () => addProvider(PRESETS[PRESETS.length - 1]));
  $('#providersBox').addEventListener('click', (ev) => {
    const btn = ev.target.closest('button[data-pact="del"]');
    if (!btn) return;
    if (state.draftProviders.length <= 1) { toast('至少保留一个模型配置', 'warn'); return; }
    syncDraftFromDom();
    const idx = Number(btn.dataset.idx);
    const removed = state.draftProviders.splice(idx, 1)[0];
    if (state.draftActive === (removed && removed.key)) {
      state.draftActive = state.draftProviders.length ? state.draftProviders[0].key : '';
    }
    renderProviderDraft();
  });
}

function closeModal() {
  $('#overlay').classList.add('hidden');
  state.modalFinding = null;
}

/* ============================== 启动 ============================== */
async function init() {
  bindEvents();
  try {
    await refreshState();
  } catch (e) {
    toast('连接服务失败：' + e.message, 'err');
    return;
  }
  renderBatches();
  renderSettings();
  const h = (location.hash || '').replace('#', '');
  switchTab(['import', 'lead', 'search', 'settings'].indexOf(h) >= 0 ? h : 'import');
  const qp = new URLSearchParams(location.search);
  const qbid = Number(qp.get('batch') || 0) || (state.batches[0] && state.batches[0].id) || 0;
  if (qp.get('group') && qbid) {
    setTimeout(() => gotoLead(qbid, qp.get('group'), qp.get('user') || ''), 300);
  } else if (qp.get('members') && qbid) {
    setTimeout(async () => { switchTab('import'); await openGroups(qbid); await loadMembers(qbid, qp.get('members'), true); }, 300);
  }
  const openId = Number(qp.get('open') || 0);
  if (openId) setTimeout(() => openDetail(openId), 500);
  if (state.activeJob && state.activeJob.status === 'running') {
    renderJobBar();
    pollJob(state.activeJob.id);
  }
}

window.addEventListener('DOMContentLoaded', init);
