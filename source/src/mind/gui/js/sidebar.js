// ═══════════════════════════════════════════════════
//  Sidebar data loading
// ═══════════════════════════════════════════════════

function _sidebarEntityUi() {
  return typeof getUiEntityUiConfig === 'function' ? (getUiEntityUiConfig() || {}) : {};
}

function _sidebarStatusIcon(status, fallback = '⬜') {
  return (typeof getUiEntityStatusConfig === 'function' ? getUiEntityStatusConfig(status)?.icon : null) || fallback;
}

function _sidebarPriorityBadge(priority) {
  return (typeof getUiEntityPriorityConfig === 'function' ? getUiEntityPriorityConfig(priority)?.badge_label : null) || '';
}

function _sidebarBalanceLabel(level, fallback = '') {
  return (typeof getUiBalanceLevelConfig === 'function' ? getUiBalanceLevelConfig(level)?.label : null) || fallback;
}

function _sidebarActionLabel(key, fallback) {
  return _sidebarEntityUi().action_labels?.[key] || fallback;
}

function _sidebarActionIcon(key, fallback) {
  return _sidebarEntityUi().action_icons?.[key] || fallback;
}

function _sidebarMessage(key, fallback) {
  return _sidebarEntityUi().messages?.[key] || fallback;
}

function _sidebarUiConfig() {
  return typeof getUiSidebarConfig === 'function' ? (getUiSidebarConfig() || {}) : {};
}

function _sidebarUiPath(path) {
  return path.split('.').reduce((acc, key) => (
    acc && typeof acc === 'object' ? acc[key] : undefined
  ), _sidebarUiConfig());
}

function _sidebarUiText(path, fallback) {
  const value = _sidebarUiPath(path);
  if (value && typeof value === 'object' && (value.en || value.ru)) {
    return typeof _uiLabel === 'function'
      ? _uiLabel({ title_i18n: value, title: fallback })
      : (value.ru || value.en || fallback);
  }
  return value == null || value === '' ? fallback : value;
}

function _sidebarUiFmt(path, fallback, vars = {}) {
  const template = _sidebarUiText(path, fallback);
  if (typeof template !== 'string') return template;
  return template.replace(/\{(\w+)\}/g, (_, key) => (
    vars[key] == null ? '' : String(vars[key])
  ));
}

function _sidebarUiError(message) {
  return _sidebarUiFmt('common.error_prefix', 'Ошибка: {message}', {message});
}

function _sidebarErrorIcon() {
  return _sidebarUiText('common.error_icon', '❌');
}

function _sidebarCommonIcon(key, fallback) {
  return _sidebarUiPath(`common.control_icons.${key}`) || fallback;
}

function _sidebarDefaultIcon(key, fallback) {
  return _sidebarUiPath(`common.default_icons.${key}`) || fallback;
}

function _sidebarActivityIcon(key, fallback) {
  return _sidebarUiPath(`common.activity_icons.${key}`) || fallback;
}

function _sidebarChannelIndicator(status, fallback) {
  return _sidebarUiPath(`channels.connection_indicators.${status}`) || fallback;
}

function _sidebarInlineError(message, style = 'color:var(--red);font-size:13px') {
  return `<div style="${style}">${esc(_sidebarErrorIcon())} ${esc(message)}</div>`;
}

const _resourceTaskLiveState = new Map();

function _resourceTaskLiveTrace(taskId) {
  const key = Number(taskId || 0);
  return key > 0 ? (_resourceTaskLiveState.get(key) || null) : null;
}

function setResourceTaskLiveTrace(payload) {
  const taskId = Number(payload?.task_id || 0);
  if (!taskId) return;
  const state = _resourceTaskLiveState.get(taskId) || {events: [], token: ''};
  const event = {
    step: payload?.step || '',
    phase: payload?.phase || '',
    kind: payload?.kind || '',
    result: payload?.result || '',
    elapsed_ms: Number(payload?.elapsed_ms || 0),
    model: payload?.model || '',
    matched_observation_ts: payload?.matched_observation_ts || '',
    detail: payload?.detail || '',
  };
  state.current = event;
  state.updatedAt = Date.now();
  state.events = [...(state.events || []), event].slice(-8);
  _resourceTaskLiveState.set(taskId, state);
}

function appendResourceTaskStepToken(taskId, token) {
  const key = Number(taskId || 0);
  const text = token == null ? '' : String(token);
  if (!key || !text) return;
  const state = _resourceTaskLiveState.get(key) || {events: [], token: ''};
  state.token = `${state.token || ''}${text}`;
  state.updatedAt = Date.now();
  _resourceTaskLiveState.set(key, state);
}

function _sidebarDestructiveAction() {
  return _sidebarUiPath('common.destructive_action') || {};
}

function _sidebarArmDeleteButton(btn) {
  const cfg = _sidebarDestructiveAction();
  if (typeof armConfirmButton !== 'function') return false;
  return armConfirmButton(btn, {
    defaultLabel: cfg.default_label || '✕',
    confirmLabel: cfg.confirm_label || '❌',
    timeoutMs: cfg.timeout_ms || 3000,
    defaultTitle: _sidebarActionLabel('delete_title', 'Удалить'),
    confirmTitle: _sidebarActionLabel('confirm_delete_detail_title', 'Нажмите ещё раз для удаления'),
    confirmOpacity: 1,
  });
}

async function updateStatus() {
  try {
    const r = await fetch('/api/status');
    const d = await r.json();
    const baseModel = d.model || '—';
    const workModel = d.work_model || '';
    if (workModel && workModel !== baseModel) {
      document.getElementById('statModel').textContent = workModel;
      document.getElementById('statModel').title = _sidebarUiFmt('status.model_title', 'Чат: {chat}\nФон: {background}{lock}', {
        chat: baseModel,
        background: workModel,
        lock: d.mode_models_locked ? ' 🔒' : '',
      });
    } else {
      document.getElementById('statModel').textContent = baseModel;
      document.getElementById('statModel').title = '';
    }
    document.getElementById('statServer').textContent = d.alive
      ? _sidebarUiText('status.server_online', 'Online')
      : _sidebarUiText('status.server_offline', 'Offline');
    document.getElementById('statServer').className = 'value ' + (d.alive ? 'ok' : 'warn');
    document.getElementById('statTools').textContent = d.tools_count || '—';
    document.getElementById('statCats').textContent = d.categories_count || '—';
    document.getElementById('statPlugins').textContent = d.plugins_count || '—';
    document.getElementById('statReflect').textContent = d.reflections_active
      ? (d.reflections_mode || _sidebarUiText('status.reflections_idle', 'idle'))
      : _sidebarUiText('status.reflections_off', 'off');
    const dot = document.getElementById('statusDot');
    dot.className = 'status-indicator' + (d.alive ? '' : ' offline');
    dot.title = d.alive
      ? _sidebarUiText('status.alive_title', 'Сознание активно')
      : _sidebarUiText('status.unavailable_title', 'Сознание недоступно');
    const label = document.getElementById('statusLabel');
    if (label) {
      label.textContent = d.alive
        ? _sidebarUiText('status.label_online', 'online')
        : _sidebarUiText('status.label_offline', 'offline');
    }
  } catch(e) {
    document.getElementById('statusDot').className = 'status-indicator offline';
    const label = document.getElementById('statusLabel');
    if (label) label.textContent = _sidebarUiText('status.label_offline', 'offline');
  }
}

function _fmtNum(n) {
  if (n >= 1000000) return (n / 1000000).toFixed(1) + 'M';
  if (n >= 1000) return (n / 1000).toFixed(1) + 'K';
  return String(n);
}

async function updateTokenStats() {
  try {
    const r = await fetch('/api/token_stats');
    const d = await r.json();
    document.getElementById('tokCalls').textContent = d.total_calls || '0';
    document.getElementById('tokEst').textContent = _fmtNum(d.total_est_tokens || 0);
    const rep = d.total_rep_tokens || 0;
    if (rep > 0) {
      const est = d.total_est_tokens || 1;
      const ratio = (rep / est * 100).toFixed(0);
      document.getElementById('tokRep').textContent = _fmtNum(rep);
      document.getElementById('tokRep').title = _sidebarUiFmt('tokens.ratio_title', '{ratio}% от оценки', {ratio});
      if (Math.abs(ratio - 100) > 20) {
        document.getElementById('tokRep').className = 'value warn';
      } else {
        document.getElementById('tokRep').className = 'value ok';
      }
    } else {
      document.getElementById('tokRep').textContent = '—';
      document.getElementById('tokRep').title = _sidebarUiText('tokens.provider_no_usage', 'Провайдер не сообщает usage');
    }
    document.getElementById('tokCost').textContent = '$' + (d.total_cost_est || 0).toFixed(4);
    const hourTokens = d.last_hour_tokens || 0;
    const hourCost = d.last_hour_cost || 0;
    document.getElementById('tokHour').textContent = `${_fmtNum(hourTokens)} / $${hourCost.toFixed(4)}`;
    document.getElementById('tokHour').title = _sidebarUiFmt('tokens.last_hour_calls_title', '{count} вызовов за час', {count: d.last_hour_calls || 0});
  } catch(e) { console.warn('updateTokenStats failed', e); }
}

async function updateReflections() {
  try {
    const r = await fetch('/api/reflections');
    const d = await r.json();
    const panel = document.getElementById('reflPanel');
    const items = d.entries || d.reflections || [];
    document.getElementById('reflCount').textContent = items.length;
    if (!items.length) {
      panel.innerHTML = `<div style="color:var(--text-faint);font-size:13px">${esc(_sidebarUiText('reflections.empty', 'Пока нет размышлений'))}</div>`;
      return;
    }
    panel.innerHTML = items.slice(0, 8).map(item => `
      <div class="item-card">
        <div class="item-title">${esc((item.title || item.description || '').substring(0,80))}</div>
        <div class="item-meta">
          ${item.category ? `<span class="item-category">${item.category}</span>` : ''}
          ${item.quality ? `<span class="item-category">${item.quality}</span>` : ''}
          #${item.id || '?'}
        </div>
      </div>
    `).join('');
  } catch(e) { console.warn('updateReflections failed', e); }
}

function _renderTaskCard(t) {
  const icon = _sidebarStatusIcon(t.status);
  const isResourceRecheck = t.is_resource_recheck === true;
  const rawDesc = t.description ? String(t.description) : '';
  const title = esc(isResourceRecheck ? (t.compact_title || t.title || '') : (t.title || ''));
  const desc = isResourceRecheck
    ? esc(t.compact_body || rawDesc)
    : (rawDesc ? esc(rawDesc) : '');
  const prio = t.priority || 'normal';
  const prioLabel = _sidebarPriorityBadge(prio);
  const source = t.source ? `<span class="item-category">${esc(t.source)}</span>` : '';
  const prioBadge = prio !== 'normal' ? `<span class="task-priority ${prio}">${prioLabel}</span>` : '';
  const startedAt = t.started_at ? `<span class="task-time">▶ ${t.started_at.substring(11, 16)}</span>` : '';
  const createdAt = t.created_at ? `<span class="task-time">${t.created_at.substring(11, 16)}</span>` : '';
  const result = (t.status === 'done' && t.result) ? `<div class="task-result">${esc(t.result)}</div>` : '';
  const error = (t.status === 'failed' && t.error) ? `<div class="task-error">${esc(t.error)}</div>` : '';
  const details = isResourceRecheck ? _renderResourceRecheckDetails(t, rawDesc) : '';
  return `<div class="item-card task-card ${t.status}">
    <div class="item-title">${icon} ${title}${prioBadge}
      <span class="task-card-actions">
        <button class="task-card-btn" onclick="event.stopPropagation();quickDeleteTask(${t.id}, this)" title="${esc(_sidebarActionLabel('delete_title', 'Удалить'))}">${esc(_sidebarActionIcon('delete', '✕'))}</button>
      </span>
    </div>
    ${desc ? `<div class="task-desc">${desc}</div>` : ''}
    ${details}
    ${result}${error}
    <div class="item-meta">
      #${t.id} ${source} ${t.status === 'in_progress' ? startedAt : createdAt}
    </div>
  </div>`;
}

function _resourceTaskArray(value) {
  return Array.isArray(value) ? value : [];
}

function _resourceTaskCostLabel(cost) {
  if (!cost || typeof cost !== 'object') return '';
  if (cost.wallclock_ms) return `${cost.wallclock_ms}ms`;
  if (cost.estimated_wallclock_ms) return `~${cost.estimated_wallclock_ms}ms`;
  if (cost.cost_class) return String(cost.cost_class);
  return '';
}

function _renderResourceRecheckLiveTrace(liveTrace) {
  if (!liveTrace || typeof liveTrace !== 'object') return '';
  const events = Array.isArray(liveTrace.events) ? liveTrace.events : [];
  const current = liveTrace.current || {};
  const currentBits = [];
  if (current.step) currentBits.push(String(current.step));
  if (current.phase) currentBits.push(String(current.phase));
  if (current.result) currentBits.push(`result:${String(current.result)}`);
  if (current.elapsed_ms) currentBits.push(`${current.elapsed_ms}ms`);
  const currentHtml = currentBits.length
    ? `<div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_live_current', 'Сейчас'))}:</strong> ${esc(currentBits.join(' · '))}</div>`
    : '';
  const eventsHtml = events.length
    ? events.map(item => {
        const parts = [];
        if (item.step) parts.push(String(item.step));
        if (item.phase) parts.push(String(item.phase));
        if (item.result) parts.push(`result:${String(item.result)}`);
        if (item.elapsed_ms) parts.push(`${item.elapsed_ms}ms`);
        return `<div class="task-desc">${esc(parts.join(' · ') || String(item.detail || 'task_step'))}</div>`;
      }).join('')
    : '';
  const tokenHtml = liveTrace.token
    ? `<div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_live_tokens', 'Токены'))}:</strong> ${esc(liveTrace.token)}</div>`
    : '';
  if (!currentHtml && !eventsHtml && !tokenHtml) return '';
  return `<div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_live', 'Live trace'))}:</strong></div>${currentHtml}${eventsHtml}${tokenHtml}`;
}

function _renderResourceRecheckDetails(t, rawDesc) {
  const target = t.target || {};
  const trigger = t.trigger || {};
  const plan = _resourceTaskArray(t.cascade_plan);
  const llmCalls = _resourceTaskArray(t.llm_calls);
  const evidence = _resourceTaskArray(trigger.evidence);
  const liveTrace = _resourceTaskLiveTrace(t.id);
  const targetLabel = target.label || t.target_label || t.target_id || t.target_type || '';
  const triggerLabel = trigger.kind || t.trigger_label || t.reason || '';
  const costLabel = _resourceTaskCostLabel(t.actual_cost || {}) || _resourceTaskCostLabel(t.estimated_cost || {});
  const liveHtml = _renderResourceRecheckLiveTrace(liveTrace);
  const planHtml = plan.length
    ? plan.map(step => {
        const estimated = step.estimated_cost || {};
        const extras = [];
        if (estimated.cost_class) extras.push(estimated.cost_class);
        if (estimated.wallclock_ms) extras.push(`~${estimated.wallclock_ms}ms`);
        const meta = extras.length ? ` <span class="item-category">${esc(extras.join(' · '))}</span>` : '';
        return `<div class="task-desc">${esc(step.kind || 'step')}: ${esc(step.step || '')}${meta}</div>`;
      }).join('')
    : `<div class="task-desc">${esc(_sidebarUiText('tasks.resource_recheck_trace_empty', 'Шаги cascade пока не записаны'))}</div>`;
  const evidenceHtml = evidence.length
    ? `<div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_evidence', 'Evidence'))}:</strong> ${esc(evidence.join(' · '))}</div>`
    : '';
  const llmHtml = llmCalls.length
    ? `<div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_llm', 'LLM'))}:</strong> ${esc(llmCalls.map(call => call.model || '?').join(', '))}</div>`
    : '';
  const rawHtml = rawDesc && rawDesc !== (t.compact_body || '')
    ? `<div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_raw', 'Сырые детали'))}:</strong> ${esc(rawDesc)}</div>`
    : '';
  return `<details class="task-inline-details">
    <summary>${esc(_sidebarUiText('tasks.resource_recheck_details', 'Подробности'))}</summary>
    <div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_target', 'Цель'))}:</strong> ${esc(targetLabel || '—')}</div>
    <div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_trigger', 'Триггер'))}:</strong> ${esc(triggerLabel || '—')}</div>
    ${evidenceHtml}
    ${liveHtml}
    <div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_plan', 'План'))}:</strong> ${esc(t.plan_summary || 'cheap-first')}</div>
    ${planHtml}
    <div class="task-desc"><strong>${esc(_sidebarUiText('tasks.resource_recheck_cost', 'Оценка'))}:</strong> ${esc(costLabel || '—')} · ttl=${esc(String(t.ttl_days || 30))}d</div>
    ${llmHtml}
    ${rawHtml}
  </details>`;
}

if (typeof window !== 'undefined') {
  Object.assign(window, {setResourceTaskLiveTrace, appendResourceTaskStepToken});
}

async function quickDeleteTask(id, btn) {
  if (_sidebarArmDeleteButton(btn)) return;
  try {
    const r = await fetch('/api/tasks/delete', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id})
    });
    if (!r.ok) { showToast(_sidebarUiText('tasks.delete_error', 'Ошибка удаления'), 'error'); return; }
    updateTasks();
    if (typeof taskMgr !== 'undefined') taskMgr.load();
    showToast(_sidebarUiFmt('tasks.delete_success', 'Задача #{id} удалена', {id}), 'success');
  } catch(e) {
    showToast(_sidebarUiFmt('tasks.delete_error_prefix', 'Ошибка удаления: {message}', {message: e}), 'error');
  }
}

async function updateTasks() {
  try {
    const r = await fetch('/api/tasks');
    const d = await r.json();
    const tasks = d.tasks || [];
    const panel = document.getElementById('taskPanel');

    // Split into active and completed
    const active = tasks.filter(t => t.status === 'in_progress' || t.status === 'pending');
    const completed = tasks.filter(t => t.status === 'done' || t.status === 'failed');

    // Sort: in_progress first, then pending
    active.sort((a, b) => (a.status === 'in_progress' ? 0 : 1) - (b.status === 'in_progress' ? 0 : 1));
    // Sort completed: newest first (by id desc)
    completed.sort((a, b) => (b.id || 0) - (a.id || 0));

    // Count label shows active, total in parentheses if there are completed
    const countEl = document.getElementById('taskCount');
    countEl.textContent = completed.length > 0
      ? `${active.length} (+${completed.length})`
      : `${active.length}`;

    if (!tasks.length) {
      panel.innerHTML = `<div style="color:var(--text-faint);font-size:13px">${esc(_sidebarMessage('no_tasks', 'Нет задач'))}</div>`;
      return;
    }

    let html = '';

    // Active tasks — always visible
    if (active.length) {
      html += active.map(t => _renderTaskCard(t)).join('');
    }

    // Completed tasks — collapsible
    if (completed.length) {
      const doneCount = completed.filter(t => t.status === 'done').length;
      const failCount = completed.filter(t => t.status === 'failed').length;
      let label = _sidebarUiFmt('tasks.completed_summary', 'Завершённые: {done} ✅', {done: doneCount});
      if (failCount) {
        label += _sidebarUiFmt('tasks.failed_suffix', ' {failed} ❌', {failed: failCount});
      }
      html += `<details class="tasks-done-wrap">`;
      html += `<summary>${label}</summary>`;
      html += `<div class="done-cards">${completed.slice(0, 20).map(t => _renderTaskCard(t)).join('')}</div>`;
      html += `</details>`;
    }

    panel.innerHTML = html;
  } catch(e) { console.warn('updateTasks failed', e); }
}

async function updateActivity() {
  try {
    const r = await fetch('/api/activity');
    const d = await r.json();

    // Balance badge
    const bb = document.getElementById('balanceBadge');
    const bl = d.balance_level || 'light';
    const tp = d.total_pending || 0;
    bb.className = 'balance-badge ' + bl;
    bb.textContent = tp > 0 ? `${_sidebarBalanceLabel(bl, bl)} (${tp})` : '';

    // Mode bar
    updateModeBar(d.reflections_mode, d.reflections_busy || (d.in_progress_tasks || []).length > 0);

    // Active process — compact: just mode icon + short title (≤50 chars)
    const processPanel = document.getElementById('activeProcessPanel');
    if (processPanel) {
      const inProgress = d.in_progress_tasks || [];
      let phtml = '';
      if (inProgress.length) {
        const activityIcon = _sidebarActivityIcon('in_progress', _sidebarStatusIcon('in_progress', '🔄'));
        phtml += inProgress.map(t => {
          const short = (t.title || '').length > 50 ? t.title.substring(0, 47) + '…' : (t.title || '');
          return `<div class="act-brief">${esc(activityIcon)} ${esc(short)}</div>`;
        }).join('');
      }
      processPanel.innerHTML = phtml;
    }
  } catch(e) { console.warn('updateActivity failed', e); }
}

async function updateActiveStacks() {
  try {
    const r = await fetch('/api/stacks');
    const d = await r.json();
    const panel = document.getElementById('activeStacksPanel');
    if (!panel || !d.stacks) return;
    const stacks = d.stacks;
    const order = d.queue_order || Object.keys(stacks);
    const allModes = [...new Set([...order, ...Object.keys(stacks)])];
    let html = '';
    const strategy = d.current_strategy || {};
    const counters = d.research_counters || {};
    if (strategy.focus_mode) {
      html += `<div class="stack-mini-row" style="border-bottom:1px solid var(--border);margin-bottom:6px;padding-bottom:6px">
        <span>${esc(_sidebarUiText('stacks.focus_icon', '🧠'))}</span>
        <span class="stack-mini-title">${esc(strategy.focus_mode)}</span>
        <span class="mgr-badge normal">${esc(_sidebarUiFmt('stacks.topics_badge', '{count} тем', {count: (strategy.reflection_topics || []).length}))}</span>
      </div>`;
    }
    for (const mode of allModes) {
      const s = stacks[mode];
      if (!s || !s.enabled) continue;
      const pending = s.pending || 0;
      const pendingBadge = pending > 0 ? `<span class="mgr-badge pending">${pending}</span>` : '<span style="color:var(--text-faint);font-size:11px">0</span>';
      html += `<div class="stack-mini-row">
        <span>${s.icon||_sidebarDefaultIcon('collection', '📦')}</span>
        <span class="stack-mini-title">${esc(s.title||mode)}</span>
        ${pendingBadge}
      </div>`;
    }
    if (counters.resource_profiles || counters.resource_observations) {
      html += `<div class="stack-mini-row" style="margin-top:6px;color:var(--text-dim)">
        <span>${esc(_sidebarUiText('stacks.profiles_icon', '🧭'))}</span>
        <span class="stack-mini-title">${_sidebarUiText('stacks.profiles_observations', 'Профили/наблюдения')}</span>
        <span style="font-size:11px">${counters.resource_profiles||0}/${counters.resource_observations||0}</span>
      </div>`;
    }
    panel.innerHTML = html || `<div style="color:var(--text-faint);font-size:12px">${_sidebarUiText('stacks.none', 'Нет стеков')}</div>`;
  } catch(e) { console.warn('updateActiveStacks failed', e); }
}

// ═══════════════════════════════════════════════════
//  Sidebar: Insights Manager
// ═══════════════════════════════════════════════════
const insightMgr = {
  data: null,

  async load() {
    const list = document.getElementById('insightMgrList');
    if (list && !this.data) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${_sidebarUiText('common.loading', 'Загрузка...')}</div>`;
    }
    try {
      const r = await fetch('/api/insights?limit=50');
      const d = await r.json();
      this.data = d.insights || [];
      document.getElementById('insightCount').textContent = this.data.length;
      this.render();
    } catch(e) {
      console.error('insightMgr.load', e);
      if (list) list.innerHTML = `<div class="mgr-empty">${_sidebarUiText('common.load_error', 'Ошибка загрузки')}</div>`;
    }
  },

  render() {
    const list = document.getElementById('insightMgrList');
    if (!this.data || !this.data.length) {
      list.innerHTML = `<div class="mgr-empty" style="padding:12px;color:var(--text-faint);font-size:13px">${_sidebarUiText('insights.empty', 'Инсайтов пока нет')}</div>`;
      return;
    }
    // Show newest first
    const items = [...this.data].reverse();
    list.innerHTML = items.map(it => {
      const text = esc(it.text || '');
      const cat = it.extra && it.extra.category ? it.extra.category : '';
      const importance = it.extra && it.extra.importance ? it.extra.importance : 'normal';
      const time = it.time || '';
      const ref = it.extra && it.extra.context_ref ? it.extra.context_ref : '';
      const impClass = importance === 'important' ? 'imp-high' : (importance === 'minor' ? 'imp-low' : '');
      return `<div class="item-card insight-card ${impClass}">
        <div class="item-title" style="font-size:13px">${text}</div>
        <div class="item-meta">
          ${cat ? `<span class="item-category">${esc(cat)}</span>` : ''}
          ${importance ? `<span class="item-category ${impClass}">${importance}</span>` : ''}
          ${ref ? `<span style="color:var(--text-faint);font-size:11px">📎 ${esc(ref)}</span>` : ''}
          <span style="color:var(--text-faint);font-size:11px;margin-left:auto">${esc(time)}</span>
        </div>
      </div>`;
    }).join('');
  }
};

const personMgr = {
  items: [],

  _params() {
    const params = new URLSearchParams();
    const q = document.getElementById('personSearchInput')?.value?.trim() || '';
    const area = document.getElementById('personAreaFilter')?.value || '';
    const importance = document.getElementById('personImportanceFilter')?.value || '';
    const lastContact = document.getElementById('personLastContactFilter')?.value || '';
    if (q) params.set('q', q);
    if (area) params.set('area', area);
    if (importance) params.set('importance_min', importance);
    if (lastContact) params.set('last_contact_days', lastContact);
    return params;
  },

  _syncAreas(areas) {
    const select = document.getElementById('personAreaFilter');
    if (!select) return;
    const current = select.value;
    const options = ['<option value="">Все area</option>'].concat((areas || []).map((area) => (
      `<option value="${esc(area)}">${esc(area)}</option>`
    )));
    select.innerHTML = options.join('');
    if (current) select.value = current;
  },

  async load() {
    const list = document.getElementById('personMgrList');
    if (!list) return;
    list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${_sidebarUiText('common.loading', 'Загрузка...')}</div>`;
    try {
      const params = this._params();
      const r = await fetch(`/api/persons?${params.toString()}`);
      const d = await r.json();
      this.items = d.persons || [];
      this._syncAreas(d.areas || []);
      const count = document.getElementById('personCount');
      if (count) count.textContent = String(this.items.length);
      this.render();
    } catch (e) {
      console.error('personMgr.load', e);
      list.innerHTML = `<div class="mgr-empty">${_sidebarUiText('common.load_error', 'Ошибка загрузки')}</div>`;
    }
  },

  render() {
    const list = document.getElementById('personMgrList');
    if (!list) return;
    if (!this.items.length) {
      list.innerHTML = `<div class="mgr-empty" style="padding:12px;color:var(--text-faint);font-size:13px">Нет confirmed persons</div>`;
      return;
    }
    list.innerHTML = this.items.map((item) => {
      const area = item.primary_area ? `<span class="mgr-badge normal">${esc(item.primary_area)}</span>` : '';
      const lastContact = item.last_contact ? `<span style="font-size:11px;color:var(--text-faint)">${esc(item.last_contact)}</span>` : '';
      const actions = ['Confirm', 'Split', 'Merge', 'Archive'].map((label) => (
        `<button class="btn" type="button" disabled title="locked">🔒 ${esc(label)}</button>`
      )).join('');
      return `<div class="item-card" onclick="personMgr.open(${Number(item.id)})">
        <div class="item-title">${esc(item.display_name || `person#${item.id}`)}</div>
        <div class="item-meta">
          <span class="mgr-badge done">${esc((item.identity_confidence || 0).toFixed(2))}</span>
          <span class="mgr-badge important">imp ${(item.importance_score || 0).toFixed(2)}</span>
          ${area}
          ${lastContact}
        </div>
        ${item.summary_short ? `<div class="task-desc">${esc(item.summary_short)}</div>` : ''}
        ${item.summary_medium ? `<div class="task-desc">${esc(item.summary_medium)}</div>` : ''}
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px" onclick="event.stopPropagation()">${actions}</div>
      </div>`;
    }).join('');
  },

  open(id) {
    if (typeof entityMgr !== 'undefined') {
      entityMgr.openEntity('person_profile', id);
    }
  },
};

if (typeof window !== 'undefined') {
  window.personMgr = personMgr;
}

// ═══════════════════════════════════════════════════
//  Sidebar: Satellites (Devices)
// ═══════════════════════════════════════════════════

const satMgr = {
  devices: null,
  relayConnected: false,
  relayConfigured: false,

  _canCheckUpdate() {
    return !!(window.AndroidShell && typeof AndroidShell.checkForUpdates === 'function');
  },

  checkForUpdates() {
    if (!this._canCheckUpdate()) return;
    const btn = document.getElementById('satSidebarUpdateBtn');
    const idleLabel = _sidebarUiText('satellites.update_button', 'Проверить апдейт');
    if (btn) {
      btn.disabled = true;
      btn.textContent = _sidebarUiText('satellites.update_button_loading', 'Проверяю...');
    }
    try {
      AndroidShell.checkForUpdates();
      showToast(_sidebarUiText('satellites.update_check_started', 'Проверка обновления запущена'), 'info');
    } catch (e) {
      showToast(_sidebarUiError(e.message), 'error');
    } finally {
      setTimeout(() => {
        const nextBtn = document.getElementById('satSidebarUpdateBtn');
        if (nextBtn) {
          nextBtn.disabled = false;
          nextBtn.textContent = idleLabel;
        }
      }, 3000);
    }
  },

  async load() {
    const list = document.getElementById('satMgrList');
    const status = document.getElementById('satRelayStatus');
    if (list && !this.devices) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${_sidebarUiText('common.loading', 'Загрузка...')}</div>`;
    }

    try {
      // Get relay status
      const sr = await fetch('/api/tool_call', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({tool: 'plugin:relay_connect', args: {action: 'status'}})
      });
      const sd = await sr.json();
      let relayInfo = {};
      if (sd.ok && sd.result) {
        try { relayInfo = JSON.parse(typeof sd.result === 'string' ? sd.result : (sd.result.result || '{}')); } catch(e) {}
      }
      this.relayConnected = relayInfo.connected || false;
      const configured = relayInfo.configured || false;
      this.relayConfigured = configured;

      if (status) {
        const updateButton = this._canCheckUpdate()
          ? `<button class="btn" id="satSidebarUpdateBtn" onclick="satMgr.checkForUpdates()" style="font-size:11px">${_sidebarUiText('satellites.update_button', 'Проверить апдейт')}</button>`
          : '';
        if (!configured) {
          status.innerHTML = `<div class="sat-status-bar not-configured">
            <span class="sat-status-dot"></span>
            <span>${_sidebarUiText('satellites.relay_not_configured', 'Relay не настроен')}</span>
            <button class="btn" onclick="satMgr.showSetupModal('login')" style="margin-left:auto;font-size:11px">${_sidebarUiText('satellites.login_button', 'Войти')}</button>
            <button class="btn primary" onclick="satMgr.showSetupModal('register')" style="font-size:11px">${_sidebarUiText('satellites.register_button', 'Регистрация')}</button>
          </div>
          ${updateButton ? `<div style="display:flex;justify-content:flex-end;margin-top:6px">${updateButton}</div>` : ''}`;
          if (list) list.innerHTML = '';
          document.getElementById('satCount').textContent = '0';
          return;
        }
        const relayState = this.relayConnected
          ? _sidebarUiText('satellites.relay_connected', 'подключён')
          : _sidebarUiText('satellites.relay_disconnected', 'отключён');
        status.innerHTML = `<div class="sat-status-bar ${this.relayConnected ? 'connected' : 'disconnected'}">
          <span class="sat-status-dot"></span>
          <span>${_sidebarUiFmt('satellites.relay_status', 'Relay {status}', {status: relayState})}</span>
          ${!this.relayConnected
            ? `<button class="btn" onclick="satMgr.connect()" style="margin-left:auto;font-size:11px">${_sidebarUiText('satellites.connect_button', 'Подключить')}</button>`
            : `<button class="btn" onclick="satMgr.disconnect()" style="margin-left:auto;font-size:11px">${_sidebarUiText('satellites.disconnect_button', 'Отключить')}</button>`}
        </div>
        ${updateButton ? `<div style="display:flex;justify-content:flex-end;margin-top:6px">${updateButton}</div>` : ''}`;
      }

      // Get devices list
      const dr = await fetch('/api/tool_call', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({tool: 'plugin:relay_connect', args: {action: 'devices'}})
      });
      const dd = await dr.json();
      if (dd.ok && dd.result) {
        const res = typeof dd.result === 'string' ? JSON.parse(dd.result) : dd.result;
        this.devices = res.devices || [];
      } else {
        this.devices = [];
      }
      document.getElementById('satCount').textContent = this.devices.length;
      this.render();
    } catch(e) {
      console.error('satMgr.load', e);
      if (list) list.innerHTML = `<div class="mgr-empty">${_sidebarUiText('common.load_error', 'Ошибка загрузки')}</div>`;
    }
  },

  render() {
    const list = document.getElementById('satMgrList');
    if (!this.devices || !this.devices.length) {
      list.innerHTML = `<div class="mgr-empty" style="padding:16px;text-align:center">
        <div style="color:var(--text-faint);font-size:13px;margin-bottom:10px">${_sidebarUiText('satellites.empty_devices', 'Нет подключённых устройств')}</div>
        <button class="btn primary" onclick="satMgr.showPairModal()" style="font-size:12px">${_sidebarUiText('satellites.connect_device_button', 'Подключить устройство')}</button>
      </div>`;
      return;
    }

    const primary = this.devices.find(d => d.device_type === 'primary');
    const satellites = this.devices.filter(d => d.device_type !== 'primary');

    let html = '';

    // Primary device — prominent card at the top
    if (primary) {
      const pStatus = primary.status || 'offline';
      const pStatusClass = pStatus === 'online' ? 'online' : 'offline';
      const pDid = (primary.device_id || primary.id || '').slice(0, 8);
      const _isDesktop = !_currentUiProfile || _currentUiProfile === 'desktop';
      html += `<div class="sat-section-label">${_sidebarUiText('satellites.primary_section', 'Primary')}</div>
        <div class="item-card sat-device-card sat-primary-card">
          <div style="display:flex;align-items:center;gap:8px">
            <span style="font-size:18px">💻</span>
            <div style="flex:1;min-width:0">
              <div class="item-title" style="font-size:13px">${esc(primary.name || _sidebarUiText('satellites.primary_name', 'Primary'))} ${_isDesktop ? `<span class="sat-you-badge">${_sidebarUiText('satellites.this_device_badge', 'это устройство')}</span>` : ''}</div>
              <div class="item-meta">
                <span class="sat-device-status ${pStatusClass}"></span>
                <span style="font-size:11px;color:var(--text-faint)">${pStatus}</span>
                <span style="font-size:10px;color:var(--text-faint);margin-left:auto">${pDid}…</span>
              </div>
            </div>
          </div>
        </div>`;
    }

    // Satellites section
    if (satellites.length) {
      html += `<div class="sat-section-label" style="margin-top:8px">${_sidebarUiText('satellites.satellites_section', 'Сателлиты')} <span class="count">${satellites.length}</span></div>`;
      html += satellites.map(d => {
        const name = esc(d.name || '?');
        const status = d.status || 'offline';
        const paired = d.is_paired;
        const did = (d.device_id || d.id || '').slice(0, 8);
        const statusClass = status === 'online' ? 'online' : 'offline';
        const pairState = typeof getUiPairStateConfig === 'function'
          ? (getUiPairStateConfig(paired ? 'paired' : 'unpaired') || {})
          : {};
        const pairBadge = `<span class="mgr-badge ${pairState.badge_class || (paired ? 'done' : 'pending')}" style="font-size:10px">${esc(pairState.label || (paired ? 'paired' : 'unpaired'))}</span>`;

        return `<div class="item-card sat-device-card">
          <div style="display:flex;align-items:center;gap:8px">
            <span style="font-size:16px">📡</span>
            <div style="flex:1;min-width:0">
              <div class="item-title" style="font-size:13px">${name}</div>
              <div class="item-meta">
                <span class="sat-device-status ${statusClass}"></span>
                <span style="font-size:11px;color:var(--text-faint)">${status}</span>
                ${pairBadge}
                <span style="font-size:10px;color:var(--text-faint);margin-left:auto">${did}…</span>
              </div>
            </div>
          </div>
        </div>`;
      }).join('');
    } else {
      html += `<div class="mgr-empty" style="padding:12px;text-align:center">
        <div style="color:var(--text-faint);font-size:12px;margin-bottom:8px">${_sidebarUiText('satellites.no_satellites', 'Нет сателлитов')}</div>
        <button class="btn primary" onclick="satMgr.showPairModal()" style="font-size:11px">${_sidebarUiText('satellites.connect_short_button', 'Подключить')}</button>
      </div>`;
    }

    list.innerHTML = html;
  },

  async connect() {
    showToast(_sidebarUiText('satellites.connect_to_relay', 'Подключение к Relay...'), 'info');
    try {
      const r = await fetch('/api/tool_call', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({tool: 'plugin:relay_connect', args: {action: 'connect'}})
      });
      const d = await r.json();
      if (d.ok && d.result && (typeof d.result === 'object' ? d.result.success : true)) {
        showToast(_sidebarUiText('satellites.connected_to_relay', 'Подключено к Relay'), 'success');
      } else {
        showToast(_sidebarUiText('satellites.connect_error', 'Ошибка подключения'), 'error');
      }
      this.load();
    } catch(e) { showToast(_sidebarUiError(e.message), 'error'); }
  },

  async disconnect() {
    try {
      await fetch('/api/tool_call', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({tool: 'plugin:relay_connect', args: {action: 'disconnect'}})
      });
      showToast(_sidebarUiText('satellites.disconnected_from_relay', 'Отключено от Relay'), 'info');
      this.load();
    } catch(e) { showToast(_sidebarUiError(e.message), 'error'); }
  },

  showPairModal() {
    if (!this.relayConfigured) {
      this.showSetupModal('register');
      return;
    }
    // Step 1: Generate pairing code
    const m = document.createElement('div');
    m.className = 'mgr-modal';
    m.innerHTML = `<div class="modal-body" style="text-align:center">
      <h3>${_sidebarUiText('satellites.pair_modal_title', 'Подключение устройства')}</h3>
      <div id="_pairContent">
        <div class="mgr-loading"><span class="mgr-spinner"></span> ${_sidebarUiText('satellites.generating_code', 'Генерация кода...')}</div>
      </div>
      <div class="modal-actions" style="justify-content:center">
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${_sidebarUiText('satellites.close_button', 'Закрыть')}</button>
      </div>
    </div>`;
    m.addEventListener('click', e => { if (e.target === m) m.remove(); });
    document.body.appendChild(m);

    // Generate code
    this._generateCode(m);
  },

  async _generateCode(modal) {
    const content = modal.querySelector('#_pairContent');
    try {
      const r = await fetch('/api/tool_call', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({tool: 'plugin:relay_connect', args: {action: 'pair'}})
      });
      const d = await r.json();
      let code = '', expires = 600;
      if (d.ok && d.result) {
        const res = typeof d.result === 'string' ? JSON.parse(d.result) : d.result;
        if (res.success) {
          code = res.code || '';
          expires = res.expires_in || 600;
        } else {
          content.innerHTML = _sidebarInlineError(res.error || _sidebarUiText('common.error', 'Ошибка'));
          return;
        }
      } else {
        content.innerHTML = _sidebarInlineError(_sidebarUiText('satellites.pair_error_generic', 'Ошибка генерации кода'));
        return;
      }

      content.innerHTML = `
        <div style="margin:16px 0">
          <div style="font-size:11px;color:var(--text-dim);text-transform:uppercase;letter-spacing:1px;margin-bottom:8px">${_sidebarUiText('satellites.pairing_code_label', 'Код пейринга')}</div>
          <div class="sat-pair-code">${esc(code)}</div>
          <div style="font-size:11px;color:var(--text-faint);margin-top:8px">${_sidebarUiFmt('satellites.expires_minutes', 'Действует {minutes} мин', {minutes: Math.floor(expires / 60)})}</div>
        </div>
        <div style="font-size:12px;color:var(--text-dim);line-height:1.5">
          ${_sidebarUiText('satellites.pair_instruction', 'Введите этот код на устройстве-сателлите')}<br>
          <code style="font-size:11px;color:var(--text-faint)">python satellite.py pair ${esc(code)}</code>
        </div>
      `;
    } catch(e) {
      content.innerHTML = _sidebarInlineError(_sidebarUiError(e.message));
    }
  },

  showSetupModal(mode = 'login') {
    const initialMode = mode === 'register' ? 'register' : 'login';
    const m = document.createElement('div');
    m.className = 'mgr-modal';
    m.innerHTML = `<div class="modal-body">
      <h3>${_sidebarUiText('satellites.setup_modal_title', 'Аккаунт Relay')}</h3>
      <div class="relay-auth-tabs" style="display:flex;gap:6px;margin-bottom:12px">
        <button class="btn ${initialMode === 'login' ? 'primary' : ''}" type="button" data-relay-mode="login">${_sidebarUiText('satellites.login_button', 'Войти')}</button>
        <button class="btn ${initialMode === 'register' ? 'primary' : ''}" type="button" data-relay-mode="register">${_sidebarUiText('satellites.register_button', 'Регистрация')}</button>
      </div>
      <label>${_sidebarUiText('satellites.relay_url_label', 'Relay URL')}</label>
      <input id="_relayUrl" type="text" value="${esc(_sidebarUiText('satellites.relay_url_value', 'https://relay.example.com:8443'))}" placeholder="${esc(_sidebarUiText('satellites.relay_url_placeholder', 'https://relay.example.com'))}">
      <div id="_relayRegisterFields" style="display:${initialMode === 'register' ? 'block' : 'none'}">
        <label>${_sidebarUiText('satellites.display_name_label', 'Имя владельца')}</label>
        <input id="_relayDisplayName" type="text" placeholder="${esc(_sidebarUiText('satellites.display_name_placeholder', 'Ваше имя'))}">
      </div>
      <label>${_sidebarUiText('satellites.email_label', 'Email')}</label>
      <input id="_relayEmail" type="email" placeholder="${esc(_sidebarUiText('satellites.email_placeholder', 'user@example.com'))}">
      <label>${_sidebarUiText('satellites.password_label', 'Пароль')}</label>
      <input id="_relayPass" type="password" placeholder="${esc(_sidebarUiText('satellites.password_placeholder', 'Пароль'))}">
      <label>${_sidebarUiText('satellites.device_name_label', 'Имя этого Koan')}</label>
      <input id="_relayDeviceName" type="text" value="${esc(_sidebarUiText('satellites.device_name_value', 'Koan Primary'))}">
      <div class="modal-actions">
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${_sidebarUiText('satellites.cancel_button', 'Отмена')}</button>
        <button class="btn primary" id="_setupSave">${_sidebarUiText('satellites.setup_connect_button', 'Подключить')}</button>
      </div>
    </div>`;
    m.addEventListener('click', e => { if (e.target === m) m.remove(); });
    document.body.appendChild(m);
    m.querySelector('#_relayEmail').focus();

    const setMode = (nextMode) => {
      m.dataset.relayMode = nextMode === 'register' ? 'register' : 'login';
      m.querySelectorAll('[data-relay-mode]').forEach((btn) => {
        btn.classList.toggle('primary', btn.dataset.relayMode === m.dataset.relayMode);
      });
      const registerFields = m.querySelector('#_relayRegisterFields');
      if (registerFields) registerFields.style.display = m.dataset.relayMode === 'register' ? 'block' : 'none';
      const saveBtn = m.querySelector('#_setupSave');
      if (saveBtn) {
        saveBtn.textContent = m.dataset.relayMode === 'register'
          ? _sidebarUiText('satellites.setup_register_button', 'Зарегистрироваться')
          : _sidebarUiText('satellites.setup_login_button', 'Войти');
      }
    };
    m.querySelectorAll('[data-relay-mode]').forEach((btn) => {
      btn.onclick = () => setMode(btn.dataset.relayMode);
    });
    setMode(initialMode);

    m.querySelector('#_setupSave').onclick = async () => {
      const url = m.querySelector('#_relayUrl').value.trim();
      const email = m.querySelector('#_relayEmail').value.trim();
      const pass = m.querySelector('#_relayPass').value;
      const authMode = m.dataset.relayMode === 'register' ? 'register' : 'login';
      const displayName = m.querySelector('#_relayDisplayName')?.value.trim() || '';
      const deviceName = m.querySelector('#_relayDeviceName')?.value.trim() || 'Koan Primary';
      if (!url || !email || !pass) { showToast(_sidebarUiText('satellites.setup_missing_fields', 'Заполни все поля'), 'error'); return; }
      const btn = m.querySelector('#_setupSave');
      btn.textContent = _sidebarUiText('satellites.setup_connect_loading', 'Подключение...');
      btn.disabled = true;
      try {
        const r = await fetch('/api/tool_call', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            tool: 'plugin:relay_connect',
            args: {action: 'setup', auth_mode: authMode, relay_url: url, email, password: pass, display_name: displayName, device_name: deviceName}
          })
        });
        const d = await r.json();
        const res = d.ok ? (typeof d.result === 'string' ? JSON.parse(d.result) : d.result) : null;
        if (res && res.success) {
          showToast(_sidebarUiText('satellites.setup_success', 'Relay настроен!'), 'success');
          m.remove();
          this.load();
        } else {
          showToast(res?.error || _sidebarUiText('satellites.setup_error', 'Ошибка настройки'), 'error');
          setMode(authMode);
          btn.disabled = false;
        }
      } catch(e) {
        showToast(_sidebarUiError(e.message), 'error');
        setMode(authMode);
        btn.disabled = false;
      }
    };
  }
};

// ═══════════════════════════════════════════════════
//  Sidebar: Tools & Projects
// ═══════════════════════════════════════════════════

async function loadToolCategories() {
  try {
    const r = await fetch('/api/tools');
    const d = await r.json();
    const cats = d.categories || [];
    let totalTools = 0;
    const panel = document.getElementById('toolsPanel');
    panel.innerHTML = cats.map(cat => {
      totalTools += cat.tools_count || 0;
      const tools = cat.tools || [];
      const uid = 'cat_' + cat.category;
      return `<div class="cat-group">
        <div class="cat-header" onclick="toggleCat('${uid}')">
          <span class="cat-icon">${cat.icon || _sidebarDefaultIcon('collection', '📦')}</span>
          <span class="cat-name">${esc(cat.title || cat.category)}</span>
          <span class="cat-count">${cat.tools_count}</span>
          <span class="cat-arrow" id="${uid}_arrow">${esc(_sidebarCommonIcon('expand_collapsed', '▸'))}</span>
        </div>
        <div class="cat-tools" id="${uid}_tools">
          ${tools.map(t => `<div class="tool-name">${esc(t)}</div>`).join('')}
        </div>
      </div>`;
    }).join('');
    document.getElementById('totalTools').textContent = totalTools;
  } catch(e) { console.warn('loadToolCategories failed', e); }
}

function toggleCat(uid) {
  const arrow = document.getElementById(uid + '_arrow');
  const tools = document.getElementById(uid + '_tools');
  if (arrow && tools) { arrow.classList.toggle('open'); tools.classList.toggle('open'); }
}

async function loadProjects() {
  try {
    const r = await fetch('/api/projects');
    const d = await r.json();
    const projects = d.projects || [];
    const panel = document.getElementById('projPanel');
    document.getElementById('projCount').textContent = projects.length;
    if (!projects.length) {
      panel.innerHTML = `<div style="color:var(--text-faint);font-size:13px">${esc(_sidebarMessage('no_projects', 'Нет проектов'))}</div>`;
      return;
    }
    panel.innerHTML = projects.map(p => {
      const statusCfg = typeof getUiProjectStatusConfig === 'function'
        ? (getUiProjectStatusConfig(p.status) || {})
        : {};
      return `<div class="proj-item">
        <div class="proj-name">
          ${statusCfg.icon || _sidebarDefaultIcon('project', '📁')}
          ${esc(p.name || p.project_name || '?')}
          <span class="proj-status ${p.status || ''}">${esc(statusCfg.label || p.status || '')}</span>
        </div>
        ${p.task ? `<div class="proj-task">${esc(p.task.substring(0,100))}</div>` : ''}
      </div>`;
    }).join('');
  } catch(e) { console.warn('loadProjects failed', e); }
}

// ═══════════════════════════════════════════════════
//  Connections Manager
// ═══════════════════════════════════════════════════
const connectionMgr = (() => {
  let _routes = [];

  const _statusClass = (status) => {
    if (status === 'ok') return 'done';
    if (status === 'auth_required') return 'pending';
    if (status === 'transport_unavailable') return 'failed';
    return 'in_progress';
  };

  const _label = (value, fallback = '') => String(value || fallback || '').trim();

  function _routeDetails(route) {
    const auth = route.auth || {};
    const account = route.account_identity || {};
    const last2fa = route.last_2fa_attempt || {};
    const lines = [
      route.channel_key ? `route: ${route.channel_key}` : '',
      account.display_label ? `account: ${account.display_label}` : '',
      route.credentials_status ? `credentials: ${route.credentials_status}` : '',
      route.session_status ? `session: ${route.session_status}` : '',
      route.read ? `read: ${route.read}` : '',
      route.send ? `send: ${route.send}` : '',
      route.verify ? `verify: ${route.verify}` : '',
      route.mailbox_count !== undefined ? `mailboxes: ${route.mailbox_count}` : '',
      route.read_only ? 'mode: read-only IMAP' : '',
      route.last_error ? `last error: ${route.last_error}` : '',
      auth.reason ? `auth: ${auth.reason}` : '',
      route.service_route_explanation || '',
      last2fa.request_id ? `recovery request #${last2fa.request_id}: ${last2fa.status || 'pending'}` : '',
      route.recovery || '',
    ].filter(Boolean);
    return lines.join('\n');
  }

  function _emailConnectForm() {
    return `<div class="mgr-row connection-add">
      <div class="mgr-title">
        <div>Email read-only</div>
        <div class="connection-auth email-auth">
          <input data-field="account" autocomplete="username" placeholder="mailbox@example.com">
          <input data-field="app_password" type="password" autocomplete="new-password" placeholder="app password">
          <button class="mgr-btn" data-action="email_connect" title="Save and test read-only IMAP">Save</button>
          <button class="mgr-btn" data-action="email_help" title="Create app-password recovery request">?</button>
        </div>
      </div>
    </div>`;
  }

  function _telegramAuthForm(route, key) {
    if (!String(route.route_type || key).startsWith('telegram')) return '';
    return `<div class="connection-auth">
      <input data-field="api_id" inputmode="numeric" autocomplete="off" placeholder="api_id">
      <input data-field="api_hash" type="password" autocomplete="off" placeholder="api_hash">
      <input data-field="phone" autocomplete="tel" placeholder="+phone">
      <input data-field="code" inputmode="numeric" autocomplete="one-time-code" placeholder="code">
      <input data-field="password" type="password" autocomplete="current-password" placeholder="2FA password">
      <button class="mgr-btn" data-action="send_code" data-route="${esc(key)}" title="Send login code">Code</button>
      <button class="mgr-btn" data-action="verify" data-route="${esc(key)}" title="Verify code or 2FA">Verify</button>
      <button class="mgr-btn" data-action="test_session" data-route="${esc(key)}" title="Test session">Test</button>
    </div>`;
  }

  function _emailAuthForm(route, key) {
    if (!String(route.route_type || key).startsWith('email')) return '';
    const account = key.startsWith('email:') ? key.slice(6) : '';
    return `<div class="connection-auth email-auth">
      <input data-field="account" autocomplete="username" placeholder="mailbox@example.com" value="${esc(account)}">
      <input data-field="app_password" type="password" autocomplete="new-password" placeholder="app password">
      <button class="mgr-btn" data-action="email_connect" data-route="${esc(key)}" title="Save and test read-only IMAP">Save</button>
      <button class="mgr-btn" data-action="test_session" data-route="${esc(key)}" title="Test read session">Test</button>
      <button class="mgr-btn" data-action="help" data-route="${esc(key)}" title="Create app-password recovery request">?</button>
    </div>`;
  }

  function _mailboxList(route) {
    const boxes = Array.isArray(route.mailboxes) ? route.mailboxes.slice(0, 6) : [];
    if (!boxes.length) return '';
    return `<div class="connection-mailboxes">${boxes.map(box => {
      const title = box.title || box.folder || box.kind || 'folder';
      const unread = Number(box.unread || 0);
      return `<span title="${esc(box.kind || 'folder')}">${esc(title)}${unread ? ` (${unread})` : ''}</span>`;
    }).join('')}</div>`;
  }

  function render() {
    const list = document.getElementById('connectionMgrList');
    if (!list) return;
    const rows = _routes.map((route) => {
      const key = _label(route.channel_key, route.route);
      const status = _label(route.connection_status, 'unknown');
      const statusClass = _statusClass(status);
      const title = _label(route.title, key);
      const details = _routeDetails(route);
      const checked = route.last_checked_at ? `<span class="mgr-date">${esc(route.last_checked_at.substring(5, 16))}</span>` : '';
      return `<div class="mgr-row connection-row" data-route="${esc(key)}">
        <div class="mgr-title">
          <div>${esc(title)}</div>
          ${details ? `<pre class="connection-details">${esc(details)}</pre>` : ''}
          ${_telegramAuthForm(route, key)}
          ${_emailAuthForm(route, key)}
          ${_mailboxList(route)}
        </div>
        <div class="mgr-meta">
          ${checked}
          <span class="mgr-badge ${statusClass}">${esc(status)}</span>
          <button class="mgr-btn" title="Reconnect" data-action="reconnect" data-route="${esc(key)}">R</button>
          <button class="mgr-btn" title="Create recovery request" data-action="help" data-route="${esc(key)}">?</button>
          <button class="mgr-btn" title="Revoke" data-action="revoke" data-route="${esc(key)}">x</button>
        </div>
      </div>`;
    }).join('');
    list.innerHTML = _emailConnectForm() + (rows || `<div class="mgr-empty">No connections</div>`);
    list.querySelectorAll('button[data-action]').forEach((btn) => {
      btn.addEventListener('click', async (event) => {
        event.preventDefault();
        event.stopPropagation();
        const route = btn.dataset.route || '';
        const action = btn.dataset.action || '';
        if (action === 'reconnect') await reconnect(route);
        if (action === 'send_code') await telegramAuth(btn, 'connect');
        if (action === 'verify') await telegramAuth(btn, 'verify');
        if (action === 'email_connect') await emailAuth(btn);
        if (action === 'email_help') await emailAuth(btn, 'recovery');
        if (action === 'test_session') await testSession(route);
        if (action === 'help') await requestRecovery(route);
        if (action === 'revoke') await revoke(route);
      });
    });
  }

  async function load() {
    const list = document.getElementById('connectionMgrList');
    if (list && !_routes.length) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> Loading...</div>`;
    }
    try {
      const data = await fetch('/api/connections/health').then(r => r.json());
      _routes = data.routes || [];
      render();
    } catch (e) {
      if (list) list.innerHTML = _sidebarInlineError(_sidebarUiError(e.message), 'padding:12px;color:var(--text-faint)');
    }
  }

  function _emailPayload(button) {
    const row = button.closest('.connection-row, .connection-add');
    const field = (name) => row?.querySelector(`[data-field="${name}"]`)?.value || '';
    const route = button.dataset.route || '';
    const accountFromRoute = route.startsWith('email:') ? route.slice(6) : '';
    return {
      channel_key: route,
      account: field('account').trim() || accountFromRoute,
      app_password: field('app_password'),
    };
  }

  async function reconnect(channelKey) {
    const res = await fetch('/api/connections/reconnect', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({channel_key: channelKey}),
    }).then(r => r.json()).catch(e => ({success: false, error: e.message}));
    showToast(res.success ? 'Connection refreshed' : (res.error || 'Reconnect failed'), res.success ? 'success' : 'error');
    await load();
  }

  function _authPayload(button) {
    const row = button.closest('.connection-row, .connection-add');
    const field = (name) => row?.querySelector(`[data-field="${name}"]`)?.value || '';
    return {
      channel_key: button.dataset.route || '',
      api_id: field('api_id').trim(),
      api_hash: field('api_hash').trim(),
      phone: field('phone').trim(),
      code: field('code').trim(),
      password: field('password'),
    };
  }

  async function telegramAuth(button, mode) {
    const payload = _authPayload(button);
    payload.action = mode;
    const res = await fetch('/api/connections/telegram-auth', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    }).then(r => r.json()).catch(e => ({success: false, error: e.message}));
    const reason = res.auth?.reason || res.error || res.next_step || '';
    showToast(res.success ? (res.next_step === 'connected' ? 'Telegram connected' : `Telegram ${reason || 'needs next step'}`) : reason, res.success ? 'success' : 'error');
    await load();
  }

  async function emailAuth(button, mode = 'connect') {
    const payload = _emailPayload(button);
    if (mode === 'recovery' && !payload.channel_key && payload.account) {
      payload.channel_key = `email:${payload.account}`;
    }
    if (mode === 'recovery' && payload.channel_key) {
      await requestRecovery(payload.channel_key);
      return;
    }
    const res = await fetch('/api/connections/email-auth', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    }).then(r => r.json()).catch(e => ({success: false, error: e.message}));
    const reason = res.auth?.reason || res.error || res.next_step || '';
    const ok = res.success && res.next_step === 'read_ok';
    const count = Number(res.mailbox_count || 0);
    showToast(ok ? `Email read OK - ${count} folders` : (reason || 'Email needs app password'), ok ? 'success' : 'error');
    await load();
  }

  async function testSession(channelKey) {
    const res = await fetch('/api/connections/test', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({channel_key: channelKey}),
    }).then(r => r.json()).catch(e => ({success: false, error: e.message}));
    const status = res.health?.connection_status || res.error || 'unknown';
    showToast(res.success ? `Session ${status}` : status, res.success && status === 'ok' ? 'success' : 'error');
    await load();
  }

  async function requestRecovery(channelKey) {
    const res = await fetch('/api/connections/recovery-request', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({channel_key: channelKey}),
    }).then(r => r.json()).catch(e => ({success: false, error: e.message}));
    showToast(res.success ? `Recovery request #${res.request_id || ''}` : (res.error || 'Recovery request failed'), res.success ? 'success' : 'error');
    await load();
  }

  async function revoke(channelKey) {
    const ok = await showAppConfirm(`Revoke ${channelKey}?`, {confirmLabel: 'Revoke'});
    if (!ok) return;
    const res = await fetch('/api/connections/revoke', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({channel_key: channelKey}),
    }).then(r => r.json()).catch(e => ({success: false, error: e.message}));
    showToast(res.success ? 'Connection revoked' : (res.error || 'Revoke failed'), res.success ? 'success' : 'error');
    await load();
  }

  return {load, render, reconnect, requestRecovery, revoke, telegramAuth, emailAuth, testSession};
})();

// ═══════════════════════════════════════════════════
//  Resource Graph Manager → workbench bridge
// ═══════════════════════════════════════════════════
const resourceGraphMgr = (() => {
  const wb = () => (typeof resourceGraphWorkbench !== 'undefined' ? resourceGraphWorkbench : null);

  async function load() {
    const bench = wb();
    if (bench) {
      if (bench.init) bench.init();
      return bench.load();
    }
    const main = document.getElementById('resourceGraphMain');
    if (main) {
      main.innerHTML = _sidebarInlineError('Resource graph workbench unavailable', 'padding:12px;color:var(--text-faint)');
    }
  }

  function render() {
    wb()?.renderGraph?.();
  }

  function selectNode(nodeId) {
    wb()?.selectNode?.(nodeId);
  }

  function selectSurface(surfaceId) {
    wb()?.selectSurface?.(surfaceId);
  }

  return {load, render, selectNode, selectSurface};
})();

// ═══════════════════════════════════════════════════
//  Identity Graph Health Manager
// ═══════════════════════════════════════════════════
const identityGraphMgr = (() => {
  let _health = null;

  const _statusClass = (status) => {
    if (status === 'ok') return 'done';
    if (status === 'warn') return 'important';
    if (status === 'pending') return 'pending';
    return 'in_progress';
  };

  const _statusLabel = (status) => {
    if (status === 'ok') return 'ok';
    if (status === 'warn') return 'needs review';
    if (status === 'pending') return 'pending';
    return status || 'unknown';
  };

  function _compactTime(value) {
    const text = String(value || '').trim();
    return text ? text.replace('T', ' ').replace('Z', '').substring(0, 16) : '—';
  }

  function _kv(map) {
    const items = Object.entries(map || {}).filter(([, count]) => Number(count || 0) > 0);
    if (!items.length) return '';
    return items.map(([key, count]) => `${key}: ${count}`).join(' · ');
  }

  function _metric(label, value) {
    if (value === undefined || value === null || value === '') return '';
    return `<span class="graph-metric"><span>${esc(label)}</span><b>${esc(String(value))}</b></span>`;
  }

  function _sectionMetrics(section) {
    const metrics = [
      _metric('count', Number(section.count || 0)),
      section.confirmed_count !== undefined ? _metric('confirmed', Number(section.confirmed_count || 0)) : '',
      section.profile_conflicts !== undefined ? _metric('profile', Number(section.profile_conflicts || 0)) : '',
      section.open_requests !== undefined ? _metric('asks', Number(section.open_requests || 0)) : '',
    ].filter(Boolean);
    const secondary = [
      _kv(section.identifier_types) ? _metric('types', _kv(section.identifier_types)) : '',
      _kv(section.roles) ? _metric('roles', _kv(section.roles)) : '',
      _kv(section.evidence_families) ? _metric('families', _kv(section.evidence_families)) : '',
      _kv(section.subject_kinds) ? _metric('subjects', _kv(section.subject_kinds)) : '',
      _kv(section.kinds) ? _metric('kinds', _kv(section.kinds)) : '',
    ].filter(Boolean);
    return `<div class="graph-metrics">${metrics.join('')}</div>${secondary.length ? `<div class="graph-metrics graph-metrics-secondary">${secondary.join('')}</div>` : ''}`;
  }

  function render() {
    const list = document.getElementById('identityGraphHealthList');
    if (!list) return;
    if (!_health) {
      list.innerHTML = `<div class="mgr-empty">Нет данных по идентичностям</div>`;
      return;
    }
    if (_health.success === false) {
      list.innerHTML = _sidebarInlineError(_health.error || 'Identity graph unavailable', 'padding:12px;color:var(--text-faint)');
      return;
    }
    const summary = _health.summary || {};
    const summaryHtml = `<div class="mgr-row identity-graph-summary resource-graph-summary">
      <div class="mgr-title graph-title">
        <div>Синхронизация идентичностей</div>
        <div class="graph-metrics">
          ${_metric('last sync', _compactTime(_health.last_sync_time))}
          ${_metric('sightings', Number(summary.identifier_sightings || 0))}
          ${_metric('subjects', Number(summary.person_profiles || 0))}
        </div>
      </div>
      <div class="mgr-meta">
        <span class="mgr-date">${esc(_compactTime(_health.generated_at))}</span>
      </div>
    </div>`;
    const sections = Array.isArray(_health.sections) ? _health.sections : [];
    const rows = sections.map((section) => {
      const status = section.status || 'unknown';
      return `<div class="mgr-row resource-graph-row" data-section="${esc(section.id || '')}">
        <div class="mgr-title graph-title">
          <div>${esc(section.label || section.id || 'section')}</div>
          ${_sectionMetrics(section)}
        </div>
        <div class="mgr-meta">
          <span class="mgr-date">${esc(_compactTime(section.last_sync_time))}</span>
          <span class="mgr-badge ${_statusClass(status)}">${esc(_statusLabel(status))}</span>
        </div>
      </div>`;
    }).join('');
    list.innerHTML = summaryHtml + (rows || `<div class="mgr-empty">Нет строк графа идентичностей</div>`);
  }

  async function load() {
    const list = document.getElementById('identityGraphHealthList');
    if (list && !_health) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> Loading...</div>`;
    }
    try {
      _health = await fetch('/api/identity-graph/health').then((r) => r.json());
      render();
    } catch (e) {
      const msg = _sidebarUiError(e.message) || 'Не удалось загрузить граф идентичностей';
      if (list) list.innerHTML = _sidebarInlineError(msg, 'padding:12px;color:var(--text-faint)');
    }
  }

  return {load, render};
})();

// ═══════════════════════════════════════════════════
//  Channels Manager
// ═══════════════════════════════════════════════════
const channelsMgr = (() => {
  const _catLabel = (key) => _sidebarUiPath(`channels.categories.${key}`) || key;
  const _CHANNEL_DEBUG_PREVIEW = /readiness\s+bootstrap|score=\d|pushed=\d|skipped=\d/i;
  const _CHANNEL_CATEGORY_ICONS = {
    koan: '🧠',
    people: '👥',
    resources: '📰',
    services: '🔧',
    koans: '🤝',
  };

  function _sanitizeChannelPreview(text) {
    const raw = String(text || '').trim();
    if (!raw) return '';
    if (_CHANNEL_DEBUG_PREVIEW.test(raw)) return '';
    if (/^readiness\b/i.test(raw)) return '';
    return raw;
  }

  function _channelListIcon(ch, category) {
    const icon = String(ch?.icon || '').trim();
    if (icon && icon !== '??' && icon !== '?') return icon;
    const cat = String(category || ch?.category || '').toLowerCase();
    return _CHANNEL_CATEGORY_ICONS[cat] || _sidebarDefaultIcon('channel', '💬');
  }

  function _channelPreviewText(text, maxLen) {
    const clean = _sanitizeChannelPreview(text);
    if (!clean) return '';
    const limit = Math.max(1, Number(maxLen) || 80);
    if (clean.length <= limit) return esc(clean);
    return esc(clean.slice(0, limit - 1).trimEnd() + '…');
  }

  let _activeKey = 'koan:self';
  let _rootChannels = [];
  const _expanded = new Set();
  const _subchannels = new Map();
  const _subchannelSyncMarks = new Map();
  const _subchannelScrollTops = new Map();

  const _connDot = (status) => {
    const title = _sidebarUiPath(`channels.connection_titles.${status}`);
    if (!title) return '';
    const className = status === 'auth_required' ? 'conn-auth' : 'conn-ok';
    return `<span class="conn-dot ${className}" title="${esc(title)}">${esc(_sidebarChannelIndicator(status, '●'))}</span>`;
  };

  const _subIcon = (sub) => {
    if (sub.icon) return sub.icon;
    const kind = sub.kind || '';
    if (kind === 'folder') return '📁';
    if (kind === 'group') return '👥';
    if (kind === 'channel') return '📢';
    if (kind === 'dm') return '💬';
    if (kind === 'bot') return '🤖';
    return '•';
  };

  const _subFlags = (sub) => {
    const flags = [];
    if (sub.is_admin) flags.push('<span class="channel-flag admin" title="admin">🛡</span>');
    if (sub.is_readonly) flags.push('<span class="channel-flag readonly" title="readonly">🔒</span>');
    return flags.join('');
  };

  const _toNumber = (value, fallback = 0) => {
    const num = Number(value);
    return Number.isFinite(num) ? num : fallback;
  };

  const _channelRecency = (item) => {
    return _toNumber(item?.last_message_at || item?.subchannels_synced_at || 0, 0);
  };

  const _compareChannelEntries = (left, right) => {
    const pinnedDiff = _toNumber(right?.pinned ? 1 : 0) - _toNumber(left?.pinned ? 1 : 0);
    if (pinnedDiff) return pinnedDiff;

    const recencyDiff = _channelRecency(right) - _channelRecency(left);
    if (recencyDiff) return recencyDiff;

    const unreadDiff = _toNumber(right?.unread || 0) - _toNumber(left?.unread || 0);
    if (unreadDiff) return unreadDiff;

    const weightDiff = _toNumber(right?.sort_weight || 0) - _toNumber(left?.sort_weight || 0);
    if (weightDiff) return weightDiff;

    return String(left?.title || left?.channel_key || '').localeCompare(
      String(right?.title || right?.channel_key || ''),
      undefined,
      { sensitivity: 'base' },
    );
  };

  const _messageSortValue = (msg) => {
    if (msg?.created_at) {
      const createdAt = Date.parse(msg.created_at);
      if (Number.isFinite(createdAt)) return createdAt;
    }
    const receivedAt = _toNumber(msg?.data?.received_at || 0, 0);
    if (receivedAt > 0) return receivedAt * 1000;
    const externalId = _toNumber(msg?.data?.external_id || 0, 0);
    if (externalId > 0) return externalId;
    return _toNumber(msg?.id || 0, 0);
  };

  const _isKnownSubchannel = (key) => {
    for (const items of _subchannels.values()) {
      if ((items || []).some(sub => sub.channel_key === key)) return true;
    }
    return false;
  };

  async function _loadSubchannels(channelKey, force = false) {
    const previous = _subchannels.get(channelKey) || [];
    if (force) _subchannels.delete(channelKey);
    if (_subchannels.has(channelKey)) return _subchannels.get(channelKey) || [];
    try {
      const qs = force ? '?refresh=1' : '';
      const res = await fetch(`/api/channels/${encodeURIComponent(channelKey)}/subchannels${qs}`).then(r => r.json());
      const items = [...(res.subchannels || [])].sort(_compareChannelEntries);
      _subchannels.set(channelKey, items);
      return items;
    } catch (_) {
      if (previous.length) {
        _subchannels.set(channelKey, previous);
        return previous;
      }
      _subchannels.set(channelKey, []);
      return [];
    }
  }

  function _renderSubchannels(channelKey) {
    const items = [...(_subchannels.get(channelKey) || [])].sort(_compareChannelEntries);
    if (!_expanded.has(channelKey)) return '';
    if (!items.length) {
      return `<div class="subchannel-list" data-parent-ch="${esc(channelKey)}"><div class="subchannel-empty">${_sidebarUiText('channels.empty_subchannels', 'Подканалов нет')}</div></div>`;
    }
    return `<div class="subchannel-list" data-parent-ch="${esc(channelKey)}">${items.map(sub => {
      const preview = _channelPreviewText(sub.last_message_preview || sub.description || '', 72);
      const unread = sub.unread > 0 ? `<span class="channel-unread">${sub.unread}</span>` : '';
      const pinned = sub.pinned ? _sidebarUiText('channels.pinned_prefix', '📌 ') : '';
      const active = sub.channel_key === _activeKey ? ' active' : '';
      return `<div class="item-card channel-item subchannel-item${active}" data-ch="${esc(sub.channel_key)}">
        <div class="item-title">${pinned}${esc(_subIcon(sub))} ${esc(sub.title || sub.channel_key)}${unread}${_subFlags(sub)}</div>
        ${preview ? `<div class="item-meta">${preview}</div>` : ''}
      </div>`;
    }).join('')}</div>`;
  }

  async function _toggleChannel(channelKey) {
    if (_expanded.has(channelKey)) {
      _expanded.delete(channelKey);
      await load();
      return;
    }
    _expanded.add(channelKey);
    await _loadSubchannels(channelKey, true);
    await load();
  }

  async function _fetchSubchannelActions(channelKey) {
    try {
      const res = await fetch(`/api/subchannels/${encodeURIComponent(channelKey)}/actions`).then(r => r.json());
      return res.success ? res : null;
    } catch (_) {
      return null;
    }
  }

  function _renderActionBar(actions) {
    if (!actions || !Array.isArray(actions.channel_actions) || !actions.channel_actions.length) return '';
    return `<div class="channel-actions-bar">${actions.channel_actions.map(action => (
      `<button class="channel-action-btn" data-action="${esc(action.id)}">${esc(action.icon || '')} ${esc(action.label || action.id)}</button>`
    )).join('')}</div>`;
  }

  function _renderMessageActions(actions, msg) {
    if (!actions || !Array.isArray(actions.message_actions) || !actions.message_actions.length) return '';
    const messageExternalId = esc((msg.data || {}).external_id || '');
    const messageId = esc(String(msg.id || ''));
    return `<div class="msg-actions">${actions.message_actions.map(action => (
      `<button class="channel-action-btn mini" title="${esc(action.label || action.id)}" data-action="${esc(action.id)}" data-msg-id="${messageId}" data-msg-external="${messageExternalId}" data-confirm="${action.confirm ? '1' : '0'}">${esc(action.icon || '•')}</button>`
    )).join('')}</div>`;
  }

  function _isTelegramChannel(key) {
    return String(key || '').startsWith('telegram:');
  }

  function _renderChannelMessageBody(text) {
    return esc(String(text || '')).replace(/\n/g, '<br>');
  }

  function _formatChannelMessageTime(createdAt, receivedAt) {
    let date = null;
    if (createdAt) {
      date = new Date(createdAt);
    } else if (receivedAt) {
      date = new Date(Number(receivedAt) * 1000);
    }
    if (!date || Number.isNaN(date.getTime())) return '';
    const timeText = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const titleText = date.toLocaleString([], {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
    return `<time class="telegram-msg-time" datetime="${esc(date.toISOString())}" title="${esc(titleText)}">${esc(timeText)}</time>`;
  }

  function _telegramMediaLabel(media) {
    const raw = String(media || '').replace(/^MessageMedia/, '').replace(/([a-z])([A-Z])/g, '$1 $2').trim();
    return raw || 'Media';
  }

  function _telegramImageAttachmentSrc(attachment) {
    const raw = String(attachment?.url || attachment?.path || '').trim();
    if (!raw) return '';
    if (/^(https?:|data:)/i.test(raw)) return raw;
    return `/api/data/file?path=${encodeURIComponent(raw.replace(/\\/g, '/'))}`;
  }

  function _telegramImageAttachments(data) {
    const attachments = Array.isArray(data?.attachments) ? data.attachments : [];
    return attachments
      .filter(attachment => {
        const type = String(attachment?.type || '').toLowerCase();
        const mimeType = String(attachment?.mime_type || '').toLowerCase();
        const path = String(attachment?.path || attachment?.url || '').toLowerCase();
        return type === 'image' || mimeType.startsWith('image/') || /\.(png|jpe?g|webp)$/.test(path);
      })
      .map(attachment => ({...attachment, src: _telegramImageAttachmentSrc(attachment)}))
      .filter(attachment => attachment.src);
  }

  function _renderTelegramImageGallery(attachments) {
    if (!attachments.length) return '';
    const galleryClass = attachments.length > 1
      ? 'telegram-msg-media-gallery multi'
      : 'telegram-msg-media-gallery';
    return `<div class="${galleryClass}">${attachments.map(attachment => (
      `<a href="${esc(attachment.src)}" target="_blank" class="telegram-msg-media-link" rel="noreferrer noopener">
        <img src="${esc(attachment.src)}" class="telegram-msg-media-thumb" alt="${esc(attachment.name || 'Telegram image')}" loading="lazy">
      </a>`
    )).join('')}</div>`;
  }

  function _mvpStatusLabel(status) {
    const token = String(status || '').trim();
    const labels = {
      draft: 'Draft',
      waiting_approval: 'Waiting approval',
      sending: 'Sending',
      sent: 'Sent',
      verified: 'Verified',
      failed: 'Failed',
      expired: 'Expired',
      rejected: 'Rejected',
    };
    return labels[token] || token.replace(/_/g, ' ');
  }

  function _renderMvpStatusChip(data) {
    const meta = data?.metadata || {};
    const status = String(meta.status_chip || meta.status || '').trim();
    if (!status || meta.kind !== 'mvp_send_state') return '';
    return `<span class="telegram-msg-chip mvp-send-status status-${esc(status)}">${esc(_mvpStatusLabel(status))}</span>`;
  }

  function _renderPinnedChip(data) {
    const meta = data?.metadata || {};
    if (!meta.pinned) return '';
    return '<span class="telegram-msg-chip">Pinned</span>';
  }

  function _renderGenericChannelMessage(actions, msg) {
    const d = msg.data || {};
    const dir = d.direction || 'in';
    const side = dir === 'out' ? 'user' : (dir === 'sys' ? 'system' : 'koan');
    const who = esc(String(d.sender || side));
    const body = _renderChannelMessageBody(msg.description || msg.title || '');
    const statusChip = _renderMvpStatusChip(d);
    const pinnedChip = _renderPinnedChip(d);
    const detailChips = [statusChip, pinnedChip].filter(Boolean);
    const details = detailChips.length ? `<div class="telegram-msg-details">${detailChips.join('')}</div>` : '';
    return `<div class="message ${side}"><div class="msg-role">${who}</div>${details}<div class="msg-body">${body}</div>${_renderMessageActions(actions, msg)}</div>`;
  }

  function _renderTelegramMessage(actions, msg) {
    const d = msg.data || {};
    const dir = d.direction || 'in';
    const side = dir === 'out' ? 'user' : (dir === 'sys' ? 'system' : 'koan');
    const bodyText = msg.description || msg.title || '';
    const imageAttachments = _telegramImageAttachments(d);
    const body = bodyText
      ? _renderChannelMessageBody(bodyText)
      : (imageAttachments.length ? '' : '<span class="telegram-msg-empty">Media message</span>');
    const author = dir !== 'out' && dir !== 'sys' && d.sender
      ? `<div class="telegram-msg-author">${esc(String(d.sender))}</div>`
      : '';
    const detailChips = [];
    const statusChip = _renderMvpStatusChip(d);
    if (statusChip) detailChips.push(statusChip);
    const pinnedChip = _renderPinnedChip(d);
    if (pinnedChip) detailChips.push(pinnedChip);
    if (d.reply_to) detailChips.push(`<span class="telegram-msg-chip">↩ Reply #${esc(String(d.reply_to))}</span>`);
    if (d.is_forwarded) detailChips.push('<span class="telegram-msg-chip">Forwarded</span>');
    if (d.media && !imageAttachments.length) detailChips.push(`<span class="telegram-msg-chip">${esc(_telegramMediaLabel(d.media))}</span>`);
    const details = detailChips.length
      ? `<div class="telegram-msg-details">${detailChips.join('')}</div>`
      : '';
    const media = _renderTelegramImageGallery(imageAttachments);
    const metaParts = [];
    if (d.views > 0) metaParts.push(`<span class="telegram-msg-views">👁 ${esc(String(d.views))}</span>`);
    if (d.edited_at) metaParts.push('<span class="telegram-msg-edited">edited</span>');
    if (d.external_id) metaParts.push(`<span class="telegram-msg-id">#${esc(String(d.external_id))}</span>`);
    const time = _formatChannelMessageTime(msg.created_at, d.received_at);
    if (time) metaParts.push(time);
    const meta = metaParts.length
      ? `<div class="telegram-msg-meta">${metaParts.join('')}</div>`
      : '';
    const bodyBlock = body ? `<div class="telegram-msg-body">${body}</div>` : '';
    return `<div class="message telegram-msg ${side}"><div class="telegram-msg-bubble">${author}${details}${media}${bodyBlock}<div class="telegram-msg-footer">${meta}</div>${_renderMessageActions(actions, msg)}</div></div>`;
  }

  function _humanizeChannelKey(key) {
    const token = String(key || '').split(':').filter(Boolean).pop() || key;
    return String(token).replace(/[_-]+/g, ' ').trim() || String(key || '');
  }

  function _findSubchannel(key) {
    for (const [parentKey, items] of _subchannels.entries()) {
      const sub = (items || []).find(item => item.channel_key === key);
      if (sub) return { sub, parentKey };
    }
    return { sub: null, parentKey: null };
  }

  function _findRootChannel(key) {
    return _rootChannels.find(ch => ch.channel_key === key) || null;
  }

  function _channelHeaderTitle(key) {
    const { sub, parentKey } = _findSubchannel(key);
    if (sub) {
      const root = _findRootChannel(parentKey);
      const resource = root?.title || _humanizeChannelKey(parentKey || key);
      const chat = sub.title || _humanizeChannelKey(key);
      return `${resource} → ${chat}`;
    }
    const root = _findRootChannel(key);
    return root?.title || _humanizeChannelKey(key);
  }

  function _channelInputPlaceholder(title) {
    const template = _sidebarUiText('channels.input_placeholder', 'Написать в {title}…');
    return String(template).replace('{title}', title || '');
  }

  function _formatActionResult(actionId, res) {
    const result = res?.result ?? res;
    if (actionId === 'list_members') {
      const members = result?.members || result?.items || (Array.isArray(result) ? result : []);
      if (Array.isArray(members) && members.length) {
        const lines = members.map((member) => {
          if (typeof member === 'string') return member;
          if (member && typeof member === 'object') {
            return member.title || member.name || member.username || member.id || JSON.stringify(member);
          }
          return String(member);
        });
        return `${_sidebarUiText('channels.members_title', 'Участники')}:\n${lines.join('\n')}`;
      }
      return _sidebarUiText('channels.members_title', 'Участники') + ': —';
    }
    if (typeof result === 'string') return result;
    if (result && typeof result === 'object') {
      if (result.message) return String(result.message);
      if (result.summary) return String(result.summary);
    }
    try {
      return JSON.stringify(result, null, 2).slice(0, 1800);
    } catch (_) {
      return String(result || '');
    }
  }

  function _showActionResult(actionId, res) {
    const text = _formatActionResult(actionId, res);
    if (typeof showToast === 'function') {
      showToast(text.slice(0, 400), 'info', 9000);
      return;
    }
    window.alert(text.slice(0, 2000));
  }

  async function _runSubchannelAction(channelKey, actionId, payload = {}) {
    const needsText = actionId === 'send_message' || actionId === 'reply_message';
    const body = { ...payload };
    if (needsText) {
      const text = window.prompt(actionId === 'reply_message' ? 'Ответ:' : 'Сообщение:', '');
      if (text == null) return;
      body.text = text;
    }
    if (payload.confirm) {
      const ok = await showAppConfirm('Подтвердить действие?', { confirmLabel: 'Выполнить' });
      if (!ok) return;
    }
    const res = await fetch(`/api/subchannels/${encodeURIComponent(channelKey)}/actions/${encodeURIComponent(actionId)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).then(r => r.json()).catch(err => ({ success: false, error: err.message }));
    if (!res.success) {
      const err = res.error || _sidebarUiText('common.error', 'Не удалось выполнить действие');
      if (typeof showToast === 'function') showToast(err, 'error');
      else window.alert(err);
      return;
    }
    if (actionId === 'edit_member') {
      const userRef = window.prompt('ID или имя участника', extra?.user_ref || '');
      if (!userRef) return;
      const memberAction = window.prompt('Действие над участником', 'tag');
      if (!memberAction) return;
      const value = window.prompt('Параметр действия (можно пусто)', '');
      payload.user_ref = userRef;
      payload.member_action = memberAction;
      payload.value = value || '';
      const res = await fetch(`/api/subchannels/${encodeURIComponent(channelKey)}/actions/${encodeURIComponent(actionId)}`, {
        method: 'POST',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify(payload),
      }).then(r => r.json());
      if (!res.success) {
        const err = res.error || _sidebarUiText('common.error', 'Не удалось выполнить действие');
        if (typeof showToast === 'function') showToast(err, 'error');
        else window.alert(err);
        return;
      }
      _showActionResult(actionId, res);
      await _openChannel(channelKey);
      return;
    }
    if (actionId === 'list_members') {
      _showActionResult(actionId, res);
    }
    await _openChannel(channelKey);
  }

  async function load() {
    const list = document.getElementById('channelMgrList');
    if (!list) return;
    try {
      const cat = document.getElementById('channelCategoryFilter')?.value || '';
      const url = '/api/channels' + (cat ? '?category=' + encodeURIComponent(cat) : '');
      const [chRes, connRes] = await Promise.all([
        fetch(url).then(r => r.json()),
        fetch('/api/channels/connection_status').then(r => r.json()).catch(() => ({})),
      ]);
      const items = chRes.channels || [];
      _rootChannels = items;
      const connMap = {};
      for (const cs of (connRes.channels || [])) connMap[cs.channel_key] = cs.connection_status;

      const liveKeys = new Set(items.map(ch => String(ch.channel_key || '')));
      for (const key of [..._subchannelSyncMarks.keys()]) {
        if (!liveKeys.has(key)) {
          _subchannelSyncMarks.delete(key);
          _subchannels.delete(key);
        }
      }
      for (const ch of items) {
        const key = String(ch.channel_key || '');
        const syncMark = _toNumber(ch.subchannels_synced_at || 0, 0);
        const prevMark = _subchannelSyncMarks.get(key);
        if (prevMark !== syncMark) {
          _subchannels.delete(key);
          _subchannelSyncMarks.set(key, syncMark);
        }
      }
      await Promise.all(
        items
          .filter(ch => _expanded.has(ch.channel_key) && !_subchannels.has(ch.channel_key))
          .map(ch => _loadSubchannels(ch.channel_key))
      );

      if (!items.length) {
        list.innerHTML = `<div style="color:var(--text-faint);font-size:13px;padding:12px">${_sidebarUiText('channels.none', 'Нет каналов')}</div>`;
        return;
      }

      const groups = new Map();
      for (const ch of items) {
        const g = ch.category || 'resources';
        if (!groups.has(g)) groups.set(g, []);
        groups.get(g).push(ch);
      }

      let html = '';
      for (const [gkey, chans] of groups) {
        const orderedChans = [...chans].sort(_compareChannelEntries);
        html += `<div class="channel-group-title">${esc(_catLabel(gkey))}</div>`;
        html += orderedChans.map(ch => {
          const chCategory = ch.category || 'resources';
          const icon  = esc(_channelListIcon(ch, chCategory));
          const title = esc(ch.title || ch.channel_key);
          const preview = _channelPreviewText(ch.last_message_preview || ch.description || '', 80);
          const unread = ch.unread > 0 ? `<span class="channel-unread">${ch.unread}</span>` : '';
          const pinned = ch.pinned ? _sidebarUiText('channels.pinned_prefix', '📌 ') : '';
          const dot    = _connDot(connMap[ch.channel_key]);
          const hasSubs = Number(ch.subchannel_count || 0) > 0;
          const expander = hasSubs ? `<button class="channel-expander" data-toggle="${esc(ch.channel_key)}" title="${_expanded.has(ch.channel_key) ? 'collapse' : 'expand'}">${_expanded.has(ch.channel_key) ? '▾' : '▸'}</button>` : '<span class="channel-expander spacer"></span>';
          const active = ch.channel_key === _activeKey ? ' active' : '';
          return `<div class="channel-root">
            <div class="item-card channel-item${active}" data-ch="${esc(ch.channel_key)}" data-root="1">
              <div class="item-title">${expander}${pinned}${icon} ${title}${unread}${dot}</div>
              ${preview ? `<div class="item-meta">${preview}</div>` : ''}
            </div>
            ${_renderSubchannels(ch.channel_key)}
          </div>`;
        }).join('');
      }
      list.innerHTML = html;

      requestAnimationFrame(() => {
        list.querySelectorAll('.subchannel-list[data-parent-ch]').forEach(scroller => {
          const parentKey = String(scroller.dataset.parentCh || '');
          if (!parentKey || !_subchannelScrollTops.has(parentKey)) return;
          scroller.scrollTop = _toNumber(_subchannelScrollTops.get(parentKey), 0);
        });
      });

      list.querySelectorAll('.channel-expander[data-toggle]').forEach(el => {
        el.addEventListener('click', async (evt) => {
          evt.preventDefault();
          evt.stopPropagation();
          await _toggleChannel(el.dataset.toggle);
        });
      });

      list.querySelectorAll('.channel-item').forEach(el => {
        el.addEventListener('click', async () => {
          const subScroller = el.classList.contains('subchannel-item') ? el.closest('.subchannel-list') : null;
          const subParentKey = String(subScroller?.dataset.parentCh || '');
          if (subScroller && subParentKey) {
            _subchannelScrollTops.set(subParentKey, subScroller.scrollTop);
          }
          _activeKey = el.dataset.ch;
          list.querySelectorAll('.channel-item').forEach(x => x.classList.remove('active'));
          el.classList.add('active');
          if (el.dataset.root === '1' && Number((chRes.channels || []).find(x => x.channel_key === _activeKey)?.subchannel_count || 0) > 0) {
            await _toggleChannel(_activeKey);
            return;
          }
          _openChannel(_activeKey);
        });
      });
    } catch(e) {
      list.innerHTML = _sidebarInlineError(_sidebarUiError(e.message), 'color:var(--text-faint);font-size:13px;padding:12px');
    }
  }

  function _enterChannelView(key, title, canSend) {
    if (typeof workspaceMgr !== 'undefined' && workspaceMgr.open) {
      workspaceMgr.open('channels');
    }
    _activeChannelKey = key;
    _activeChannelCanSend = !!canSend;
    const messages = document.getElementById('messages');
    if (messages) {
      messages.classList.remove('telegram-thread');
      messages.querySelectorAll('.feed-entry, .bg-live-entry, .bg-done-entry').forEach(el => el.remove());
    }
    const headerTitle = title || _channelHeaderTitle(key);
    // Hide or adapt the chat input
    const inputArea = document.querySelector('.input-area');
    if (inputArea) {
      if (canSend) {
        // Keep input visible — repurpose it for channel messaging
        inputArea.style.display = '';
        const inp = document.getElementById('input');
        if (inp) inp.placeholder = _channelInputPlaceholder(headerTitle);
      } else {
        inputArea.style.display = 'none';
      }
    }
    // Show channel header in overlay controls
    const overlay = document.getElementById('chatOverlayControls');
    if (overlay) {
      overlay.innerHTML = `<div class="channel-view-header">
        <button class="channel-close-btn" id="channelCloseBtn">← ${_sidebarUiText('channels.back_to_chat', 'Лента')}</button>
        <span class="channel-view-title">${esc(headerTitle)}</span>
      </div>`;
      document.getElementById('channelCloseBtn')?.addEventListener('click', _exitChannelView);
    }
  }

  function _exitChannelView() {
    _activeChannelKey = null;
    _activeChannelCanSend = false;
    // Restore chat input
    const inputArea = document.querySelector('.input-area');
    if (inputArea) inputArea.style.display = '';
    const inp = document.getElementById('input');
    if (inp) inp.placeholder = 'Напишите сообщение…';
    // Clear channel header
    const overlay = document.getElementById('chatOverlayControls');
    if (overlay) overlay.innerHTML = '';
    // Reload feed
    feed.items = [];
    if (typeof feedLoad === 'function') feedLoad();
    // Update sidebar active state
    _activeKey = 'koan:self';
    load();
  }

  async function _openChannel(key) {
    try { await fetch(`/api/channels/${encodeURIComponent(key)}/read`, {method:'POST'}); } catch(_) {}
    if (key === 'koan:self') { _exitChannelView(); return; }
    const messages = document.getElementById('messages');
    const channelList = document.querySelector('.sidebar-scroll') || document.getElementById('channelMgrList');
    const preservedScrollTop = channelList ? channelList.scrollTop : 0;
    if (!messages) return;
    // Determine a human-readable title for the header
    const subInfo = [...(_subchannels.values())].flatMap(v => v || []).find(s => s.channel_key === key);
    const isReadonly = subInfo?.is_readonly ?? false;
    const caps = subInfo?.capabilities || {};
    // can_send defaults to true if not readonly (mirrors server logic)
    const canSend = !isReadonly && (caps.can_send !== false);
    const headerTitle = subInfo?.title
      ? _channelHeaderTitle(key)
      : (_findRootChannel(key)?.title || _channelHeaderTitle(key));
    _enterChannelView(key, headerTitle, canSend);
    messages.innerHTML = `<div style="color:var(--text-faint);padding:12px">${_sidebarUiText('channels.loading_messages', 'Загрузка…')}</div>`;
    try {
      const [res, actions] = await Promise.all([
        fetch(`/api/channels/${encodeURIComponent(key)}/messages?limit=50`).then(r => r.json()),
        _isKnownSubchannel(key) ? _fetchSubchannelActions(key) : Promise.resolve(null),
      ]);
      const isTelegram = _isTelegramChannel(key);
      messages.classList.toggle('telegram-thread', isTelegram);
      const msgs = [...(res.messages || [])].sort((left, right) => {
        const tsDiff = _messageSortValue(left) - _messageSortValue(right);
        if (tsDiff) return tsDiff;
        return _toNumber(left?.id || 0, 0) - _toNumber(right?.id || 0, 0);
      });
      if (!msgs.length) {
        messages.innerHTML = `${_renderActionBar(actions)}<div class="channel-empty-state">${esc(_sidebarUiText('channels.empty_messages', 'Здесь появятся сообщения. Напишите первое сообщение ниже.'))}</div>`;
        messages.querySelectorAll('.channel-action-btn[data-action]').forEach(btn => {
          btn.addEventListener('click', async () => {
            await _runSubchannelAction(key, btn.dataset.action);
          });
        });
        return;
      }
      messages.innerHTML = _renderActionBar(actions) + msgs.map(m => (
        isTelegram ? _renderTelegramMessage(actions, m) : _renderGenericChannelMessage(actions, m)
      )).join('');
      messages.querySelectorAll('.channel-action-btn[data-action]').forEach(btn => {
        btn.addEventListener('click', async (evt) => {
          evt.preventDefault();
          evt.stopPropagation();
          await _runSubchannelAction(key, btn.dataset.action, {
            message_id: btn.dataset.msgId || '',
            message_external_id: btn.dataset.msgExternal || '',
            confirm: btn.dataset.confirm === '1',
          });
        });
      });
      messages.scrollTop = messages.scrollHeight;
      await load();
      if (channelList) {
        requestAnimationFrame(() => {
          channelList.scrollTop = preservedScrollTop;
        });
      }
    } catch(e) {
      messages.innerHTML = _sidebarInlineError(_sidebarUiError(e.message), 'color:var(--text-faint);padding:12px');
    }
  }

  function openAddChannelWizard() {
    if (typeof onboardingMgr !== 'undefined' && typeof onboardingMgr.openPanel === 'function') {
      onboardingMgr.wizardStep = 2;
      onboardingMgr.openPanel();
      return;
    }
    if (typeof connectionMgr !== 'undefined' && typeof switchTab === 'function') {
      switchTab('connections');
      if (typeof connectionMgr.load === 'function') connectionMgr.load();
    }
  }

  return {
    load,
    openChannel: _openChannel,
    openAddChannelWizard,
    activeChannelKey: () => _activeChannelKey,
    exitChannelView: _exitChannelView,
  };
})();

if (typeof window !== 'undefined') {
  Object.assign(window, {insightMgr, satMgr, connectionMgr, resourceGraphMgr, identityGraphMgr, channelsMgr});
}
