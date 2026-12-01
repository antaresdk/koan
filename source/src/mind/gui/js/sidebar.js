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

function _sidebarInlineError(message, variant = 'error') {
  const className = variant === 'muted' ? 'sidebar-notice-muted'
    : variant === 'muted-body' ? 'sidebar-notice-muted-body' : 'sidebar-notice-error';
  return `<div class="${className}">${esc(_sidebarErrorIcon())} ${esc(message)}</div>`;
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

// T-1404 (решение владельца Q-033б): ключ хранилища паролей живёт в системном
// хранилище ОС. Если пришлось откатиться на файл — деградация видна ПОСТОЯННО:
// строка рисуется на каждом обновлении статуса, пока откат не снят.
function renderCredentialKeyBadge(state) {
  if (typeof settingsMgr !== 'undefined' && settingsMgr.updateCredentialKeyState) {
    settingsMgr.updateCredentialKeyState(state);
  }
  const row = document.getElementById('statCredKeyRow');
  const value = document.getElementById('statCredKey');
  if (!row || !value) return;
  const badge = state && state.badge;
  if (!badge) {
    row.hidden = true;
    value.textContent = '—';
    value.title = '';
    return;
  }
  row.hidden = false;
  value.className = 'value warn';
  value.textContent = '⚠ ' + (badge.title || _sidebarUiText(
    'status.credentials_key_degraded', 'Ключ паролей — в файле'));
  const parts = [badge.text || '', badge.detail || ''].filter(Boolean);
  if (state.location) parts.push(state.location);
  value.title = parts.join('\n');
}

// Header connection is established by /api/status, not by model/process liveness.
let _headerConnected = null;
let _headerMindAlive = null;
let _headerStreamObserver = null;

function syncHeaderStatus() {
  const cfg = typeof getUiChromeConfig === 'function' ? getUiChromeConfig('status_indicator') || {} : {};
  const texts = cfg.texts || {};
  const label = document.getElementById('statusLabel');
  const indicator = document.getElementById('statusDot');
  const responding = _headerConnected === true && typeof streaming !== 'undefined' && streaming;
  const text = _headerConnected === null ? texts.checking
    : !_headerConnected ? texts.disconnected
    : responding ? texts.responding
    : _headerMindAlive === false ? texts.stopped : texts.connected;
  if (label && label.textContent !== text) label.textContent = text;
  if (indicator) {
    const state = _headerConnected === null ? 'connecting' : _headerConnected ? 'connected' : 'disconnected';
    indicator.className = 'status-indicator chip-status ' + state;
    const icon = indicator.querySelector('.status-icon');
    if (icon && icon.dataset.state !== state) {
      icon.innerHTML = cfg.icons?.[state] || '';
      icon.dataset.state = state;
    }
    indicator.title = !_headerConnected && _headerConnected !== null
      ? texts.reconnecting : text;
    indicator.setAttribute('aria-label', (responding ? texts.responding : text) || '');
  }
  const badge = document.getElementById('headerAnswering');
  if (badge) badge.hidden = !responding;
  if (!_headerStreamObserver) {
    const messages = document.getElementById('messages');
    if (messages) {
      _headerStreamObserver = new MutationObserver(syncHeaderStatus);
      _headerStreamObserver.observe(messages, {childList: true, subtree: true, attributes: true, attributeFilter: ['class']});
    }
  }
}

async function setHeaderDeveloperMode(toggle) {
  const requested = toggle.checked;
  const restoreFocus = document.activeElement === toggle;
  const leavingDebug = !requested && window.location.pathname.startsWith('/debug/');
  toggle.disabled = true;
  try {
    const response = await fetch('/api/mode_models', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({show_developer_tools: requested}),
    });
    if (!response.ok) throw new Error('Не удалось изменить режим разработчика');
    const result = await response.json();
    if (!result.ok || result.show_developer_tools !== requested) throw new Error('Режим разработчика не изменён');
    if (typeof settingsMgr !== 'undefined') settingsMgr.showDeveloperTools = requested;
    await loadUiManifest();
    if (leavingDebug) {
      window.history.replaceState({}, '', '/');
      if (typeof switchTab === 'function') switchTab('settings');
    }
  } catch (error) {
    toggle.checked = !requested;
    showToast(getUiChromeConfig('shell')?.developer_error || '', 'error');
  } finally {
    toggle.disabled = false;
    if (restoreFocus && document.activeElement === document.body) {
      toggle.focus({preventScroll: true});
    }
  }
}

// Each section owns its request generation and last successful snapshot.
// Late responses cannot replace a newer observation, including its error state.
const _activityReads = new Map();
function _activityObject(value) {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}
function _activityItems(value) {
  return Array.isArray(value) && value.every(_activityObject);
}
function _activityNumber(value) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}
function _activityCount(value) {
  return _activityNumber(value) ? value : '—';
}
function _activityLoadState(key, state) {
  const card = document.getElementById('tabInfoSection' + key);
  const label = document.getElementById('activityState' + key);
  if (card) {
    card.dataset.loadState = state;
    card.setAttribute('aria-busy', String(state === 'loading' || state === 'refreshing'));
  }
  if (label) label.textContent = _sidebarUiText('activity.' + state, {
    loading: 'Загрузка…', refreshing: 'Обновление…', ready: '',
    stale: 'Не удалось обновить. Показаны прежние данные.',
    error: 'Данные недоступны. Попробуйте обновить страницу.',
  }[state]);
}
async function _activityRead(key, url, validate, render, onError) {
  const prior = _activityReads.get(key);
  const state = {generation: (prior?.generation || 0) + 1, known: prior?.known || false};
  _activityReads.set(key, state);
  _activityLoadState(key, state.known ? 'refreshing' : 'loading');
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error('Unavailable activity section');
    const data = await response.json();
    if (_activityReads.get(key) !== state) return;
    if (!_activityObject(data) || data.success === false || !validate(data)) {
      throw new Error('Invalid activity section');
    }
    render(data);
    state.known = true;
    _activityLoadState(key, 'ready');
  } catch (error) {
    if (_activityReads.get(key) !== state) return;
    _activityLoadState(key, state.known ? 'stale' : 'error');
    if (onError) onError(state.known);
  }
}
async function refreshActivityPage() {
  const button = document.getElementById('activityRefresh');
  if (button?.disabled) return;
  if (button) button.disabled = true;
  try {
    await Promise.all([updateActivity(), updateActiveStacks(), updateStatus(),
      updateTokenStats(), updateReflections(), updateTasks()]);
  } finally {
    if (button) button.disabled = false;
  }
}
async function updateStatus() {
  return _activityRead('Status', '/api/status', d => typeof d.alive === 'boolean', d => {
    _headerConnected = true;
    _headerMindAlive = d.alive;
    syncHeaderStatus();
    const baseModel = d.model || '—';
    const workModel = d.work_model || '';
    document.getElementById('statModel').textContent = workModel || baseModel;
    document.getElementById('statModel').title = workModel && workModel !== baseModel
      ? _sidebarUiFmt('status.model_title', 'Чат: {chat}\nФон: {background}{lock}', {
        chat: baseModel, background: workModel, lock: d.mode_models_locked ? ' 🔒' : '',
      }) : '';
    document.getElementById('statServer').textContent = d.alive
      ? _sidebarUiText('status.server_online', 'Online')
      : _sidebarUiText('status.server_offline', 'Offline');
    document.getElementById('statServer').className = 'value ' + (d.alive ? 'ok' : 'warn');
    document.getElementById('statTools').textContent = _activityCount(d.tools_count);
    document.getElementById('statCats').textContent = _activityCount(d.categories_count);
    document.getElementById('statPlugins').textContent = _activityCount(d.plugins_count);
    document.getElementById('statReflect').textContent = typeof d.reflections_active !== 'boolean' ? '—'
      : d.reflections_active ? (d.reflections_mode || _sidebarUiText('status.reflections_idle', 'idle'))
        : _sidebarUiText('status.reflections_off', 'off');
    renderCredentialKeyBadge(d.credentials_key);
  }, () => {
    _headerConnected = false;
    syncHeaderStatus();
  });
}

function _fmtNum(n) {
  if (n >= 1000000) return (n / 1000000).toFixed(1) + 'M';
  if (n >= 1000) return (n / 1000).toFixed(1) + 'K';
  return String(n);
}

async function updateTokenStats() {
  return _activityRead('Tokens', '/api/token_stats', () => true, d => {
    document.getElementById('tokCalls').textContent = _activityCount(d.total_calls);
    document.getElementById('tokEst').textContent = _fmtNum(_activityCount(d.total_est_tokens));
    const rep = document.getElementById('tokRep');
    rep.className = 'value';
    rep.textContent = '—';
    rep.title = _sidebarUiText('tokens.provider_no_usage', 'Провайдер не сообщает usage');
    if (_activityNumber(d.total_rep_tokens) && d.total_rep_tokens > 0) {
      rep.textContent = _fmtNum(d.total_rep_tokens);
      rep.title = '';
      if (_activityNumber(d.total_est_tokens) && d.total_est_tokens > 0) {
        const ratio = (d.total_rep_tokens / d.total_est_tokens * 100).toFixed(0);
        rep.title = _sidebarUiFmt('tokens.ratio_title', '{ratio}% от оценки', {ratio});
        rep.className = 'value ' + (Math.abs(ratio - 100) > 20 ? 'warn' : 'ok');
      }
    }
    const money = value => _activityNumber(value) ? '$' + value.toFixed(4) : '—';
    document.getElementById('tokCost').textContent = money(d.total_cost_est);
    document.getElementById('tokHour').textContent = `${_fmtNum(_activityCount(d.last_hour_tokens))} / ${money(d.last_hour_cost)}`;
    document.getElementById('tokHour').title = _sidebarUiFmt('tokens.last_hour_calls_title', '{count} вызовов за час', {count: _activityCount(d.last_hour_calls)});
  });
}

async function updateReflections() {
  const panel = document.getElementById('reflPanel');
  const count = document.getElementById('reflCount');
  if (!panel || !count) return;
  return _activityRead('Reflections', '/api/reflections', d => d.success === true && _activityItems(d.items), d => {
    const items = d.items;
    count.textContent = items.length;
    if (!items.length) {
      panel.innerHTML = `<div class="activity-empty">${esc(_sidebarUiText('reflections.empty', 'Пока нет размышлений'))}</div>`;
      return;
    }
    panel.innerHTML = items.slice(0, 8).map(item => `
      <div class="item-card">
        <div class="item-title">${esc(String(item.title || '').substring(0,80))}</div>
        <div class="item-meta">
          ${item.category ? `<span class="item-category">${esc(String(item.category))}</span>` : ''}
          ${item.quality ? `<span class="item-category">${esc(String(item.quality))}</span>` : ''}
          #${esc(String(item.id ?? '?'))}
        </div>
      </div>
    `).join('');
  }, known => {
    if (known) return;
    count.textContent = '—';
    panel.innerHTML = `<div role="status">${esc(_sidebarUiText('reflections.unavailable', 'Не удалось загрузить размышления'))}</div>`;
  });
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
  return _activityRead('Tasks', '/api/tasks', d => _activityItems(d.tasks), d => {
    const tasks = d.tasks;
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
      panel.innerHTML = `<div class="activity-empty">${esc(_sidebarMessage('no_tasks', 'Нет задач'))}</div>`;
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
  });
}

async function updateActivity() {
  return _activityRead('Activity', '/api/activity', d => _activityItems(d.in_progress_tasks)
    && typeof d.reflections_busy === 'boolean', d => {
    const bb = document.getElementById('balanceBadge');
    const bl = typeof d.balance_level === 'string' ? d.balance_level : '';
    const tp = _activityCount(d.total_pending);
    bb.className = 'balance-badge';
    if (['light', 'medium', 'heavy', 'critical'].includes(bl)) bb.classList.add(bl);
    bb.textContent = typeof tp === 'number' && tp > 0 ? `${_sidebarBalanceLabel(bl, bl)} (${tp})` : '';
    updateModeBar(d.reflections_mode, d.reflections_busy || d.in_progress_tasks.length > 0);
    const panel = document.getElementById('activeProcessPanel');
    if (!panel) return;
    const icon = _sidebarActivityIcon('in_progress', _sidebarStatusIcon('in_progress', '🔄'));
    panel.innerHTML = d.in_progress_tasks.map(t =>
      `<div class="act-brief">${esc(icon)} ${esc(String(t.title || ''))}</div>`
    ).join('') || `<p class="activity-empty">${esc(_sidebarUiText('activity.no_running_tasks', 'Нет выполняемых задач'))}</p>`;
  });
}

async function updateActiveStacks() {
  return _activityRead('ActiveStacks', '/api/stacks', d => _activityObject(d.stacks)
    && Object.values(d.stacks).every(_activityObject), d => {
    const panel = document.getElementById('activeStacksPanel');
    if (!panel) return;
    const stacks = d.stacks;
    const order = Array.isArray(d.queue_order) ? d.queue_order : Object.keys(stacks);
    const allModes = [...new Set([...order, ...Object.keys(stacks)])];
    let html = '';
    const strategy = d.current_strategy || {};
    const counters = d.research_counters || {};
    if (strategy.focus_mode) {
      html += `<div class="stack-mini-row activity-stack-focus">
        <span>${esc(_sidebarUiText('stacks.focus_icon', '🧠'))}</span>
        <span class="stack-mini-title">${esc(strategy.focus_mode)}</span>
        <span class="chip-mono is-active">${esc(_sidebarUiFmt('stacks.topics_badge', '{count} тем', {count: Array.isArray(strategy.reflection_topics) ? strategy.reflection_topics.length : '—'}))}</span>
      </div>`;
    }
    for (const mode of allModes) {
      const stack = stacks[mode];
      if (!stack || !stack.enabled) continue;
      const pending = _activityCount(stack.pending);
      const badge = typeof pending === 'number' && pending > 0 ? 'chip-entity yellow' : 'activity-stack-count';
      html += `<div class="stack-mini-row">
        <span>${esc(stack.icon || _sidebarDefaultIcon('collection', '📦'))}</span>
        <span class="stack-mini-title">${esc(stack.title || mode)}</span>
        <span class="${badge}">${pending}</span>
      </div>`;
    }
    if (_activityNumber(counters.resource_profiles) || _activityNumber(counters.resource_observations)) {
      html += `<div class="stack-mini-row activity-stack-resources">
        <span>${esc(_sidebarUiText('stacks.profiles_icon', '🧭'))}</span>
        <span class="stack-mini-title">${esc(_sidebarUiText('stacks.profiles_observations', 'Профили/наблюдения'))}</span>
        <span class="activity-stack-count">${_activityCount(counters.resource_profiles)}/${_activityCount(counters.resource_observations)}</span>
      </div>`;
    }
    panel.innerHTML = html || `<div class="activity-empty">${esc(_sidebarUiText('stacks.none', 'Нет стеков'))}</div>`;
  });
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
      list.innerHTML = `<div class="mgr-empty">${esc(_sidebarUiText('insights.empty', 'Инсайтов пока нет'))}</div>`;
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
      return `<div class="mgr-row insight-card ${impClass}">
        <div class="mgr-title insight-text item-title">${text}</div>
        <div class="mgr-meta insight-meta">
          ${cat ? `<span class="chip-status mgr-chip">${esc(cat)}</span>` : ''}
          ${importance ? `<span class="chip-status mgr-chip ${_mgrChipKind(importance)}">${esc(importance)}</span>` : ''}
          ${ref ? `<span class="mgr-date insight-ref">${esc(ref)}</span>` : ''}
          <span class="mgr-date insight-time">${esc(time)}</span>
        </div>
      </div>`;
    }).join('');
  }
};

const personMgr = {
  items: [],
  selectedId: null,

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
    const options = [`<option value="">${esc(_personUiText('all_areas', 'Все области'))}</option>`].concat((areas || []).map((area) => (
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
      list.innerHTML = `<div class="mgr-empty person-list-empty">${esc(_personUiText('empty', 'Нет подтверждённых людей'))}</div>`;
      return;
    }
    list.innerHTML = this.items.map((item) => {
      const area = _personText(item.primary_area);
      const lastContact = _personTimestamp(item.last_contact)?.full || '';
      const metricLabels = [];
      const metrics = ['identity_confidence', 'importance_score'].map(key => {
        const value = _personScore(item[key]);
        if (!value) return '';
        const label = `${_personUiText('fields.'+key, key)}: ${value}`;
        metricLabels.push(label);
        return `<span class="chip-mono is-active" title="${esc(label)}">${esc(value)}</span>`;
      }).join('');
      const id = Number(item.id);
      const validId = Number.isSafeInteger(id) && id > 0 && (typeof item.id === 'number' || typeof item.id === 'string');
      const name = _personText(item.display_name) || `${_personUiText('person', 'Человек')}${validId ? ' №'+id : ''}`;
      const initial = Array.from(name.trim())[0] || '';
      const avatar = /^[\p{L}\p{N}]$/u.test(initial) ? initial.toLocaleUpperCase() : '·';
      const subtitle = [lastContact, area].filter(Boolean).join(' · ') || _personText(item.summary_short);
      const active = validId && id === this.selectedId;
      const accessibleLabel = [name, subtitle, ...metricLabels].filter(Boolean).join('; ');
      return `<button class="item-card person-row${active ? ' active' : ''}" type="button"
          data-person-id="${validId ? id : ''}" aria-label="${esc(accessibleLabel)}"
          ${active ? 'aria-current="page"' : ''} ${validId ? '' : 'disabled'}>
        <span class="person-avatar" aria-hidden="true">${esc(avatar)}</span>
        <span class="person-row-copy"><span class="item-title">${esc(name)}</span>
          ${subtitle ? `<span class="item-meta" title="${esc(subtitle)}">${esc(subtitle)}</span>` : ''}</span>
        ${metrics ? `<span class="person-row-metrics" aria-hidden="true">${metrics}</span>` : ''}
      </button>`;
    }).join('');
    list.querySelectorAll('button[data-person-id]:not(:disabled)').forEach(row => {
      row.onclick = () => this.open(Number(row.dataset.personId));
    });
  },

  select(id) {
    this.selectedId = id !== null && Number.isSafeInteger(Number(id)) && Number(id) > 0 ? Number(id) : null;
    document.querySelectorAll('#personMgrList [data-person-id]').forEach(row => {
      const active = this.selectedId !== null && Number(row.dataset.personId) === this.selectedId;
      row.classList.toggle('active', active);
      if (active) row.setAttribute('aria-current', 'page');
      else row.removeAttribute('aria-current');
    });
  },

  open(id) {
    if (!Number.isSafeInteger(id) || id <= 0) return;
    if (typeof entityMgr !== 'undefined') {
      return entityMgr.openEntity('person_profile', id);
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
          ? `<button class="sat-text-mono btn" id="satSidebarUpdateBtn" onclick="satMgr.checkForUpdates()">${_sidebarUiText('satellites.update_button', 'Проверить апдейт')}</button>`
          : '';
        if (!configured) {
          status.innerHTML = `<div class="sat-status-bar not-configured">
            <span class="sat-status-dot"></span>
            <span>${_sidebarUiText('satellites.relay_not_configured', 'Relay не настроен')}</span>
            <button class="sat-relay-action btn" onclick="satMgr.showSetupModal('login')">${_sidebarUiText('satellites.login_button', 'Войти')}</button>
            <button class="btn btn-primary btn-2xs" onclick="satMgr.showSetupModal('register')">${_sidebarUiText('satellites.register_button', 'Регистрация')}</button>
          </div>
          ${updateButton ? `<div class="sat-update-actions">${updateButton}</div>` : ''}`;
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
            ? `<button class="sat-relay-action btn" onclick="satMgr.connect()">${_sidebarUiText('satellites.connect_button', 'Подключить')}</button>`
            : `<button class="sat-relay-action btn" onclick="satMgr.disconnect()">${_sidebarUiText('satellites.disconnect_button', 'Отключить')}</button>`}
        </div>
        ${updateButton ? `<div class="sat-update-actions">${updateButton}</div>` : ''}`;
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
      list.innerHTML = `<div class="sat-empty mgr-empty">
        <div class="sat-empty-message">${_sidebarUiText('satellites.empty_devices', 'Нет подключённых устройств')}</div>
        <button class="btn btn-primary btn-sm" onclick="satMgr.showPairModal()">${_sidebarUiText('satellites.connect_device_button', 'Подключить устройство')}</button>
      </div>`;
      return;
    }

    const primary = this.devices.find(d => d.device_type === 'primary');
    const satellites = this.devices.filter(d => d.device_type !== 'primary');

    const statusLabel = value => {
      const state = value === 'online' || value === 'offline' ? value : 'unknown';
      const fallback = {online: 'На связи', offline: 'Не в сети', unknown: 'Статус неизвестен'};
      return esc(_sidebarUiText('satellites.device_status_' + state, fallback[state]));
    };
    let html = '';

    // Primary device — prominent card at the top
    if (primary) {
      const pStatus = primary.status;
      const pStatusClass = pStatus === 'online' ? 'online' : 'offline';
      const pDid = String(primary.device_id || primary.id || '').slice(0, 8);
      const _isDesktop = !_currentUiProfile || _currentUiProfile === 'desktop';
      html += `<div class="sat-section-label">${_sidebarUiText('satellites.primary_section', 'Главное устройство')}</div>
        <div class="item-card sat-device-card sat-primary-card">
          <div class="sat-device-row">
            <span class="sat-primary-icon">💻</span>
            <div class="sat-device-main">
              <div class="sat-device-title item-title">${esc(primary.name || _sidebarUiText('satellites.primary_name', 'Основное устройство'))} ${_isDesktop ? `<span class="sat-you-badge">${_sidebarUiText('satellites.this_device_badge', 'это устройство')}</span>` : ''}</div>
              <div class="item-meta">
                <span class="sat-device-status ${pStatusClass}"></span>
                <span class="sat-meta">${statusLabel(pStatus)}</span>
                <span class="sat-device-id">${esc(pDid)}…</span>
              </div>
            </div>
          </div>
        </div>`;
    }

    // Satellites section
    if (satellites.length) {
      html += `<div class="sat-secondary-heading sat-section-label">${_sidebarUiText('satellites.satellites_section', 'Сателлиты')} <span class="count">${satellites.length}</span></div>`;
      html += satellites.map(d => {
        const name = esc(d.name || '?');
        const status = d.status;
        const paired = d.is_paired;
        const did = String(d.device_id || d.id || '').slice(0, 8);
        const statusClass = status === 'online' ? 'online' : 'offline';
        const pairState = typeof getUiPairStateConfig === 'function'
          ? (getUiPairStateConfig(paired ? 'paired' : 'unpaired') || {})
          : {};
        const pairLabel = _uiLabel({title_i18n: pairState.label_i18n,
          title: paired ? 'Сопряжено' : 'Не сопряжено'});
        const pairBadge = `<span class="sat-text-mono sat-pair-state chip-entity ${paired ? 'neutral' : 'yellow'}">${esc(pairLabel)}</span>`;

        return `<div class="item-card sat-device-card">
          <div class="sat-device-row">
            <span class="sat-device-icon">📡</span>
            <div class="sat-device-main">
              <div class="sat-device-title item-title">${name}</div>
              <div class="item-meta">
                <span class="sat-device-status ${statusClass}"></span>
                <span class="sat-meta">${statusLabel(status)}</span>
                ${pairBadge}
                <span class="sat-device-id">${esc(did)}…</span>
              </div>
            </div>
          </div>
        </div>`;
      }).join('');
    } else {
      html += `<div class="sat-empty-secondary mgr-empty">
        <div class="sat-empty-secondary-message">${_sidebarUiText('satellites.no_satellites', 'Нет сателлитов')}</div>
        <button class="btn btn-primary btn-2xs" onclick="satMgr.showPairModal()">${_sidebarUiText('satellites.connect_short_button', 'Подключить')}</button>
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
    m.innerHTML = `<div class="sat-pair-modal modal-body">
      <h3>${_sidebarUiText('satellites.pair_modal_title', 'Подключение устройства')}</h3>
      <div id="_pairContent">
        <div class="mgr-loading"><span class="mgr-spinner"></span> ${_sidebarUiText('satellites.generating_code', 'Генерация кода...')}</div>
      </div>
      <div class="sat-centered-actions modal-actions">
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
        <div class="sat-pair-content">
          <div class="sat-pair-label">${_sidebarUiText('satellites.pairing_code_label', 'Код пейринга')}</div>
          <div class="sat-pair-code">${esc(code)}</div>
          <div class="sat-pair-expiry">${_sidebarUiFmt('satellites.expires_minutes', 'Действует {minutes} мин', {minutes: Math.floor(expires / 60)})}</div>
        </div>
        <div class="sat-pair-instruction">
          ${_sidebarUiText('satellites.pair_instruction', 'Введите этот код на устройстве-сателлите')}<br>
          <code class="sat-meta">python satellite.py pair ${esc(code)}</code>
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
      <div class="sat-auth-tabs relay-auth-tabs">
        <button class="btn ${initialMode === 'login' ? 'btn-primary' : 'btn-secondary'}" type="button" data-relay-mode="login">${_sidebarUiText('satellites.login_button', 'Войти')}</button>
        <button class="btn ${initialMode === 'register' ? 'btn-primary' : 'btn-secondary'}" type="button" data-relay-mode="register">${_sidebarUiText('satellites.register_button', 'Регистрация')}</button>
      </div>
      <label>${_sidebarUiText('satellites.relay_url_label', 'Relay URL')}</label>
      <input id="_relayUrl" type="text" value="${esc(_sidebarUiText('satellites.relay_url_value', ''))}" placeholder="${esc(_sidebarUiText('satellites.relay_url_placeholder', 'https://relay.example.com'))}">
      <label>${_sidebarUiText('satellites.relay_tls_sha256_label', 'Отпечаток сертификата SHA-256 (необязательно)')}</label>
      <input id="_relayTlsSha256" type="text" autocomplete="off" spellcheck="false" placeholder="${esc(_sidebarUiText('satellites.relay_tls_sha256_placeholder', 'AB:CD:…'))}">
      <div class="sat-tls-hint form-hint">${_sidebarUiText('satellites.relay_tls_sha256_hint', 'Нужен, только если у Relay собственный сертификат. Отпечаток знает администратор Relay.')}</div>
      <div id="_relayRegisterFields" class="sat-register-fields">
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
        <button class="btn btn-primary" id="_setupSave">${_sidebarUiText('satellites.setup_connect_button', 'Подключить')}</button>
      </div>
    </div>`;
    m.addEventListener('click', e => { if (e.target === m) m.remove(); });
    document.body.appendChild(m);
    m.querySelector('#_relayEmail').focus();

    const setMode = (nextMode) => {
      m.dataset.relayMode = nextMode === 'register' ? 'register' : 'login';
      m.querySelectorAll('[data-relay-mode]').forEach((btn) => {
        const selected = btn.dataset.relayMode === m.dataset.relayMode;
        btn.classList.toggle('btn-primary', selected);
        btn.classList.toggle('btn-secondary', !selected);
        btn.setAttribute('aria-pressed', String(selected));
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
      const tlsSha256 = m.querySelector('#_relayTlsSha256')?.value.trim() || '';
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
        // Пароль идёт отдельным маршрутом формы мимо диспетчера инструментов
        // (ARCH-1092, «Вход пароля Relay»): ни журнала, ни ленты, ни SSE.
        const r = await fetch('/api/relay/setup', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({auth_mode: authMode, relay_url: url, email, password: pass, display_name: displayName, device_name: deviceName, relay_tls_sha256: tlsSha256})
        });
        const res = await r.json().catch(() => null);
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
    panel.innerHTML = cats.map((cat, index) => {
      totalTools += cat.tools_count || 0;
      const tools = cat.tools || [];
      const uid = 'cat_' + index;
      return `<div class="mgr-row cat-group">
        <button type="button" class="btn btn-ghost cat-header" aria-expanded="false" aria-controls="${uid}_tools" onclick="toggleCat('${uid}')">
          ${cat.icon ? `<span class="cat-icon" aria-hidden="true">${esc(cat.icon)}</span>` : ''}
          <span class="cat-name">${esc(cat.title || cat.category)}</span>
          <span class="chip-status mgr-chip">${esc(String(cat.tools_count ?? '—'))}</span>
          <span class="cat-arrow" id="${uid}_arrow">${esc(_sidebarCommonIcon('expand_collapsed', '▸'))}</span>
        </button>
        <div class="cat-tools" id="${uid}_tools">
          ${tools.map(t => `<button type="button" class="tool-name" data-tool="${esc(t)}" title="${esc((typeof _toolCardText === 'function' && _toolCardText().open) || '')}">${esc(t)}</button>`).join('')}
        </div>
      </div>`;
    }).join('');
    document.getElementById('totalTools').textContent = totalTools;
    panel.onclick = event => {
      const button = event.target.closest('button.tool-name[data-tool]');
      if (button && typeof openToolCard === 'function') openToolCard(button.dataset.tool);
    };
  } catch(e) { console.warn('loadToolCategories failed', e); }
}

function toggleCat(uid) {
  const arrow = document.getElementById(uid + '_arrow');
  const tools = document.getElementById(uid + '_tools');
  if (arrow && tools) {
    arrow.classList.toggle('open');
    const open = tools.classList.toggle('open');
    arrow.closest('button')?.setAttribute('aria-expanded', String(open));
  }
}

async function loadProjects() {
  try {
    const r = await fetch('/api/projects');
    const d = await r.json();
    const projects = d.projects || [];
    const panel = document.getElementById('projPanel');
    document.getElementById('projCount').textContent = projects.length;
    if (!projects.length) {
      panel.innerHTML = `<div class="mgr-empty">${esc(_sidebarMessage('no_projects', 'Нет проектов'))}</div>`;
      return;
    }
    panel.innerHTML = projects.map(p => {
      const statusCfg = typeof getUiProjectStatusConfig === 'function'
        ? (getUiProjectStatusConfig(p.status) || {})
        : {};
      return `<div class="mgr-row proj-item">
        <div class="proj-name">
          ${esc(p.name || p.project_name || '?')}
          <span class="chip-status mgr-chip ${_mgrChipKind(p.status)}">${esc(statusCfg.label || p.status || '')}</span>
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
  let _routes = [], _loadVersion = 0, _pending = false, _reload = false;
  const _readChecks = new Map();
  const text = key => _sidebarUiText(`connections.${key}`, key);
  const fmt = (key, vars) => _sidebarUiFmt(`connections.${key}`, key, vars);
  const statusText = value => _sidebarUiText(`connections.statuses.${value}`, value || text('statuses.unknown'));
  const statusClass = status => status === 'ok' ? 'done' : status === 'auth_required' ? 'pending' : 'failed';
  const list = () => {
    const overlay = document.getElementById('onboardingOverlay');
    return (overlay?.classList.contains('visible') && document.getElementById('onboardingConnectionList'))
      || document.getElementById('connectionMgrList');
  };
  const keyOf = route => String(route.channel_key || route.route || '');
  const rowOf = button => button?.closest('.connection-row, .connection-add');
  const field = (row, name) => row?.querySelector(`[data-field="${name}"]`)?.value || '';
  const input = (name, type = 'text', value = '', autocomplete = 'off') =>
    `<label class="connection-field"><span>${esc(text(name))}</span><input data-field="${name}" type="${type}" autocomplete="${autocomplete}" aria-label="${esc(text(name))}" value="${esc(value)}"${name === 'api_id' ? ' inputmode="numeric"' : ''}></label>`;
  const button = (action, key = '') => `<button class="btn ${action === 'revoke' ? 'btn-danger' : 'btn-default'} mgr-btn" data-action="${action}" data-route="${esc(key)}">${esc(text(action))}</button>`;

  function details(route) {
    const lines = [
      ['route', keyOf(route)], ['account_label', route.account_identity?.display_label],
      ['credentials', route.credentials_status && statusText(route.credentials_status)],
      ['read', route.read && statusText(route.read)], ['send', route.send && statusText(route.send)],
      ['verify_label', route.verify && statusText(route.verify)],
      ['mailboxes', route.mailbox_count], ['last_error', route.last_error],
      ['recovery_request', route.last_2fa_attempt?.request_id],
    ].filter(([, value]) => value !== undefined && value !== null && value !== '');
    return lines.map(([label, value]) => `${text(label)}: ${value}`)
      .concat([route.auth?.reason, route.read_only ? text('read_only') : '',
        route.service_route_explanation, route.recovery].filter(Boolean)).join('\n');
  }

  function checklist(route) {
    const read = _readChecks.get(keyOf(route));
    // ConnectionHealthProbe describes capability and auth, not an actual fetch.
    const auth = route.auth?.authenticated;
    const rows = [
      ['auth', auth === true ? text('statuses.ok') : auth === false ? text('needs_auth') : text('statuses.unknown')],
      ['session', statusText(route.session_status)],
      ['read_check', read ? text(read.ok === true ? 'read_ok' : 'read_failed') : text('read_unknown')],
    ];
    const proof = read ? `<p class="connection-read-evidence">${esc(text('read_source'))}${read.last_checked_at ? ` · ${esc(read.last_checked_at)}` : ''}${Number.isInteger(read.event_count) && read.event_count >= 0 ? ` · ${esc(text('events'))}: ${read.event_count}` : ''}${read.reason ? ` · ${esc(read.reason)}` : ''}</p>` : '';
    return `<section class="connection-checks"><h4>${esc(text('checks'))}</h4><ul>${rows.map(([name, value]) => `<li data-check="${name}"><span>${esc(text(name))}</span><span>${esc(value)}</span></li>`).join('')}</ul>${proof}</section>`;
  }

  function codeCell(number) {
    return `<input class="connection-code-cell" inputmode="numeric" autocomplete="${number === 1 ? 'one-time-code' : 'off'}" aria-label="${esc(fmt('code_cell', {number}))}">`;
  }

  function telegramForm(route, key) {
    if (!String(route.route_type || key).startsWith('telegram')) return '';
    return `<div class="connection-auth">${input('api_id')}${input('api_hash', 'password')}${input('phone', 'tel', '', 'tel')}
      <fieldset class="connection-code"><legend>${esc(text('code'))}</legend><input type="hidden" data-field="code">
        <div class="connection-code-cells">${Array.from({length:5}, (_, i) => codeCell(i + 1)).join('')}</div></fieldset>
      ${input('password', 'password', '', 'current-password')}
      <div class="connection-actions">${button('send_code', key)}${button('verify', key)}${button('test_session', key)}</div></div>`;
  }

  function emailForm(key = '') {
    return `<div class="connection-auth email-auth">${input('account', 'email', key.startsWith('email:') ? key.slice(6) : '', 'username')}
      ${input('app_password', 'password', '', 'new-password')}<div class="connection-actions">
      ${button('save', key)}${key ? button('test_session', key) : ''}${button('help', key)}</div></div>`;
  }

  function bindCode(group) {
    const cells = () => [...group.querySelectorAll('.connection-code-cell')];
    const sync = () => { group.querySelector('[data-field="code"]').value = cells().map(cell => cell.value).join(''); };
    const distribute = (target, value, replaceTail = false) => {
      const chars = Array.from(value.replace(/\s+/g, ''));
      const start = cells().indexOf(target);
      while (cells().length < start + chars.length) {
        group.querySelector('.connection-code-cells').insertAdjacentHTML('beforeend', codeCell(cells().length + 1));
      }
      if (replaceTail) cells().slice(start).forEach(cell => { cell.value = ''; });
      chars.forEach((char, offset) => { cells()[start + offset].value = char; });
      if (!chars.length) target.value = '';
      sync();
      const next = cells()[Math.min(start + Math.max(1, chars.length), cells().length - 1)];
      next.focus();
      if (next !== cells().at(-1)) next.select();
    };
    group.addEventListener('input', event => {
      if (event.target.matches('.connection-code-cell')) distribute(event.target, event.target.value);
    });
    group.addEventListener('paste', event => {
      if (!event.target.matches('.connection-code-cell')) return;
      event.preventDefault();
      distribute(event.target, event.clipboardData.getData('text'), true);
    });
    group.addEventListener('keydown', event => {
      const at = cells().indexOf(event.target);
      if (at < 0) return;
      if (event.key === 'Backspace' && !event.target.value && at > 0) {
        event.preventDefault(); cells()[at - 1].value = ''; cells()[at - 1].focus(); sync();
      } else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        event.preventDefault();
        const next = cells()[Math.max(0, Math.min(at + (event.key === 'ArrowLeft' ? -1 : 1), cells().length - 1))];
        next.focus(); next.select();
      }
    });
  }

  function render() {
    if (!list() || _pending) return;
    const rows = _routes.map(route => {
      const key = keyOf(route), status = route.connection_status || 'unknown';
      const boxes = Array.isArray(route.mailboxes) ? route.mailboxes.slice(0, 6) : [];
      return `<article class="mgr-row connection-row" data-route="${esc(key)}"><header class="connection-head">
        <h3>${esc(route.title || key)}</h3><span class="chip-status mgr-chip ${statusClass(status)}">${esc(statusText(status))}</span></header>
        <div class="connection-body">${checklist(route)}<details class="connection-disclosure"><summary>${esc(text('details'))}</summary><pre class="connection-details">${esc(details(route))}</pre></details>
        ${telegramForm(route, key)}${String(route.route_type || key).startsWith('email') ? emailForm(key) : ''}
        <div class="connection-mailboxes">${boxes.map(box => `<span>${esc(box.title || box.folder || box.kind || '')}${Number(box.unread) > 0 ? ` (${Number(box.unread)})` : ''}</span>`).join('')}</div>
        ${route.last_checked_at ? `<time class="mgr-date">${esc(route.last_checked_at)}</time>` : ''}
        <div class="connection-actions">${button('reconnect', key)}${button('help', key)}${button('revoke', key)}</div></div></article>`;
    }).join('');
    list().innerHTML = `<article class="mgr-row connection-add"><header class="connection-head"><h3>${esc(text('email_title'))}</h3></header><div class="connection-body">${emailForm()}</div></article>` +
      (rows || `<div class="mgr-empty">${esc(text('none'))}</div>`) +
      `<aside class="connection-directions"><h3>${esc(text('directions_title'))}</h3><p>${esc(text('directions_body'))}</p></aside>`;
    list().querySelectorAll('.connection-code').forEach(bindCode);
    list().querySelectorAll('button[data-action]').forEach(btn => btn.addEventListener('click', async event => {
      event.preventDefault(); event.stopPropagation();
      if (_pending) return;
      if (list()?.id === 'onboardingConnectionList' && typeof onboardingMgr !== 'undefined' && onboardingMgr.state?.stand_notice) {
        showToast(onboardingMgr.state.stand_notice);
        return;
      }
      _pending = true; ++_loadVersion;
      const row = rowOf(btn), key = btn.dataset.route || '';
      row.setAttribute('aria-busy', 'true');
      try {
        const action = btn.dataset.action;
        if (action === 'send_code' || action === 'verify') await telegramAuth(btn, action === 'send_code' ? 'connect' : 'verify');
        else if (action === 'save') await emailAuth(btn);
        else if (action === 'test_session') await testSession(key);
        else if (action === 'reconnect') await reconnect(key);
        else if (action === 'revoke') await revoke(key);
        else if (action === 'help') {
          const target = key || (field(row, 'account').trim() ? `email:${field(row, 'account').trim()}` : '');
          if (!target) throw new Error(text('empty_recovery'));
          await requestRecovery(target);
        }
      } catch (error) {
        _reload = false;
        let output = row.querySelector('.connection-error');
        if (!output) { output = document.createElement('p'); output.className = 'connection-error'; output.setAttribute('role', 'alert'); row.append(output); }
        output.textContent = error.message || text('failed');
      } finally {
        _pending = false; row.removeAttribute('aria-busy');
        if (_reload) { _reload = false; await load(); }
      }
    }));
  }

  async function load() {
    if (_pending) { _reload = true; return; }
    const version = ++_loadVersion;
    if (list() && !_routes.length) list().innerHTML = `<div class="mgr-loading">${esc(text('loading'))}</div>`;
    try {
      const response = await fetch('/api/connections/health');
      const data = await response.json();
      if (version !== _loadVersion) return;
      if (!response.ok || data.success !== true || !Array.isArray(data.routes)) throw new Error(data.error || text('failed'));
      _routes = data.routes;
      for (const key of _readChecks.keys()) {
        if (!_routes.some(route => keyOf(route) === key && route.auth?.authenticated === true)) _readChecks.delete(key);
      }
      render();
    } catch (error) {
      if (version !== _loadVersion) return;
      _routes = []; _readChecks.clear();
      if (list()) list().innerHTML = _sidebarInlineError(error.message || text('failed'));
    }
  }

  async function post(path, payload) {
    const response = await fetch(`/api/connections/${path}`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
    const data = await response.json();
    if (!response.ok || data.success !== true) {
      const error = new Error(data.error || text('failed'));
      error.result = data;
      throw error;
    }
    return data;
  }

  function clearSecrets(row) {
    row?.querySelectorAll('input[type="password"], .connection-code-cell, [data-field="code"]').forEach(input => { input.value = ''; });
  }

  function invalidateRead(key) {
    _readChecks.delete(key);
    const row = [...(list()?.querySelectorAll('.connection-row') || [])].find(item => item.dataset.route === key);
    const value = row?.querySelector('[data-check="read_check"] > span:last-child');
    if (value) value.textContent = text('read_unknown');
    row?.querySelector('.connection-read-evidence')?.remove();
  }

  async function telegramAuth(btn, action) {
    const row = rowOf(btn), channel_key = btn.dataset.route || '';
    invalidateRead(channel_key);
    const payload = {channel_key, action};
    for (const name of ['api_id','api_hash','phone','code','password']) payload[name] = name === 'password' ? field(row, name) : field(row, name).trim();
    if (action === 'connect') payload.code = '';
    else if (!payload.code) throw new Error(text('verify_code'));
    const data = await post('telegram-auth', payload);
    if (data.auth?.authenticated === true) {
      clearSecrets(row); showToast(text('telegram_connected')); await load();
    } else if (['needs_code', 'needs_2fa'].includes(data.auth?.reason)) {
      // The native adapter requires the same code again alongside a 2FA password.
      // Keep this form alive through both challenges; never persist its values.
      _reload = false;
      let notice = row.querySelector('.connection-notice');
      if (!notice) { notice = document.createElement('p'); notice.className = 'connection-notice'; notice.setAttribute('role', 'status'); row.append(notice); }
      notice.textContent = text(data.auth.reason === 'needs_2fa' ? 'verify_2fa' : 'verify_code');
      row.querySelector('.connection-error')?.remove();
      if (data.health && keyOf(data.health) === channel_key) row.querySelector('.connection-checks').outerHTML = checklist(data.health);
      row.querySelector(data.auth.reason === 'needs_2fa' ? '[data-field="password"]' : '.connection-code-cell')?.focus();
    } else throw new Error(data.auth?.reason || text('failed'));
  }

  async function emailAuth(btn) {
    const row = rowOf(btn), channel_key = btn.dataset.route || '';
    const account = field(row, 'account').trim() || channel_key.slice(6);
    invalidateRead(channel_key || `email:${account.toLowerCase()}`);
    let data;
    try { data = await post('email-auth', {channel_key, account, app_password:field(row, 'app_password')}); }
    catch (error) {
      const result = error.result;
      if (result?.read_check?.ok === false && result.auth?.authenticated === true) {
        _readChecks.set(result.channel_key || channel_key || `email:${account.toLowerCase()}`, result.read_check);
        if (result.health && row.querySelector('.connection-checks')) row.querySelector('.connection-checks').outerHTML = checklist(result.health);
      }
      throw error;
    }
    clearSecrets(row);
    const key = data.channel_key || channel_key || `email:${account.toLowerCase()}`;
    if (data.read_check && typeof data.read_check.ok === 'boolean') _readChecks.set(key, data.read_check);
    showToast(text(data.read_check?.ok === true ? 'read_ok' : 'read_failed'), data.read_check?.ok === true ? 'success' : 'error');
    await load();
  }

  async function reconnect(channel_key) {
    invalidateRead(channel_key);
    await post('reconnect', {channel_key}); showToast(text('refreshed')); await load();
  }
  async function testSession(channel_key) {
    const data = await post('test', {channel_key});
    showToast(statusText(data.health?.connection_status), data.health?.connection_status === 'ok' ? 'success' : 'error');
    await load();
  }
  async function requestRecovery(channel_key) {
    const data = await post('recovery-request', {channel_key});
    showToast(`${text('recovery_request')}: ${data.request_id || ''}`); await load();
  }
  async function revoke(channel_key) {
    if (!await showAppConfirm(fmt('revoke_question', {route:channel_key}), {confirmLabel:text('revoke')})) return;
    invalidateRead(channel_key);
    const data = await post('revoke', {channel_key});
    if (data.deleted?.success === false || data.unregistered === false) throw new Error(text('failed'));
    showToast(text('revoked')); await load();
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
      main.innerHTML = _sidebarInlineError('Resource graph workbench unavailable', 'muted');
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
  let _request = 0;
  let _loading = false;
  let _failed = false;

  const _text = (path, fallback) => {
    const value = path.split('.').reduce((current, key) => (
      current && typeof current === 'object' && Object.hasOwn(current, key) ? current[key] : undefined
    ), _sidebarUiConfig().identity_health);
    if (value && typeof value === 'object' && (value.ru || value.en)) {
      return typeof _uiLabel === 'function'
        ? _uiLabel({title_i18n: value, title: fallback}) : (value.ru || value.en || fallback);
    }
    return typeof value === 'string' && value ? value : fallback;
  };
  const _record = value => value && typeof value === 'object' && !Array.isArray(value);
  const _count = value => Number.isSafeInteger(value) && value >= 0 ? value : undefined;
  const _statusClass = status => status === 'warn' || status === 'pending' ? 'yellow' : 'neutral';
  const _statusLabel = status => _text(`statuses.${status}`, _text('statuses.unknown', 'Неизвестно'));

  function _compactTime(value) {
    const text = typeof value === 'string' ? value.trim() : '';
    return text ? text.replace('T', ' ').replace('Z', '').substring(0, 16) : '—';
  }

  function _kv(map) {
    if (!_record(map)) return '';
    return Object.entries(map).filter(([, count]) => _count(count) > 0)
      .map(([key, count]) => `${_text('terms.' + key, key)}: ${count}`).join(' · ');
  }

  function _metric(label, value) {
    if (value === undefined || value === null || value === '') return '';
    return `<span class="graph-metric"><span>${esc(label)}</span><b>${esc(String(value))}</b></span>`;
  }

  function _sectionMetrics(section) {
    const metrics = [
      _metric(_text('metrics.count', 'Количество'), _count(section.count)),
      _metric(_text('metrics.confirmed', 'Подтверждены'), _count(section.confirmed_count)),
      _metric(_text('metrics.profile', 'Профили'), _count(section.profile_conflicts)),
      _metric(_text('metrics.asks', 'Запросы'), _count(section.open_requests)),
    ].filter(Boolean);
    const secondary = [
      _metric(_text('metrics.types', 'Типы'), _kv(section.identifier_types)),
      _metric(_text('metrics.roles', 'Роли'), _kv(section.roles)),
      _metric(_text('metrics.families', 'Основания'), _kv(section.evidence_families)),
      _metric(_text('metrics.subjects', 'Субъекты'), _kv(section.subject_kinds)),
      _metric(_text('metrics.kinds', 'Виды'), _kv(section.kinds)),
    ].filter(Boolean);
    return `${metrics.length ? `<div class="graph-metrics">${metrics.join('')}</div>` : ''}${secondary.length ? `<div class="graph-metrics graph-metrics-secondary">${secondary.join('')}</div>` : ''}`;
  }

  function render() {
    const list = document.getElementById('identityGraphHealthList');
    if (!list) return;
    list.setAttribute('aria-busy', String(_loading));
    if (_loading) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${esc(_text('loading', 'Загрузка…'))}</div>`;
      return;
    }
    if (_failed) {
      list.innerHTML = `<div class="sidebar-notice-muted" role="alert">${esc(_text('unavailable', 'Не удалось загрузить сводку идентичностей.'))}</div>
        <button type="button" class="btn btn-secondary" data-identity-retry>${esc(_text('retry', 'Повторить'))}</button>`;
      list.querySelector('[data-identity-retry]').onclick = load;
      return;
    }
    if (!_health) {
      list.innerHTML = `<div class="mgr-empty">${esc(_text('empty', 'Нет данных по идентичностям'))}</div>`;
      return;
    }
    const summary = _health.summary;
    const summaryHtml = `<div class="mgr-row identity-graph-summary resource-graph-summary">
      <div class="mgr-title graph-title">
        <div>${esc(_text('title', 'Синхронизация идентичностей'))}</div>
        <div class="graph-metrics">
          ${_metric(_text('metrics.last_sync', 'Последняя синхронизация'), _compactTime(_health.last_sync_time))}
          ${_metric(_text('metrics.sightings', 'Наблюдения'), _count(summary.identifier_sightings))}
          ${_metric(_text('metrics.profiles', 'Профили'), _count(summary.person_profiles))}
        </div>
      </div>
      <div class="mgr-meta"><span class="mgr-date">${esc(_compactTime(_health.generated_at))}</span></div>
    </div>`;
    const rows = _health.sections.map(section => {
      const status = typeof section.status === 'string' ? section.status : 'unknown';
      const id = typeof section.id === 'string' ? section.id : '';
      const label = _text(`sections.${id}`, typeof section.label === 'string' && section.label
        ? section.label : _text('section', 'Источник'));
      return `<div class="mgr-row resource-graph-row" data-section="${esc(id)}">
        <div class="mgr-title graph-title"><div>${esc(label)}</div>${_sectionMetrics(section)}</div>
        <div class="mgr-meta">
          <span class="mgr-date">${esc(_compactTime(section.last_sync_time))}</span>
          <span class="chip-entity ${_statusClass(status)}">${esc(_statusLabel(status))}</span>
        </div>
      </div>`;
    }).join('');
    list.innerHTML = summaryHtml + (rows || `<div class="mgr-empty">${esc(_text('empty_sources', 'Нет данных по источникам идентичностей'))}</div>`);
  }

  async function load() {
    const request = ++_request;
    _loading = true;
    _failed = false;
    render();
    try {
      const response = await fetch('/api/identity-graph/health');
      if (!response.ok) throw new Error('identity health unavailable');
      const health = await response.json();
      if (!_record(health) || health.success !== true || !_record(health.summary)
          || !Array.isArray(health.sections) || !health.sections.every(_record)) {
        throw new Error('invalid identity health');
      }
      if (request === _request) _health = health;
    } catch (_) {
      if (request === _request) {
        _health = null;
        _failed = true;
      }
    } finally {
      if (request === _request) {
        _loading = false;
        render();
      }
    }
  }

  return {load, render};
})();

// ═══════════════════════════════════════════════════
//  Channels Manager
// ═══════════════════════════════════════════════════
const channelsMgr = (() => {
  let _channelRequest = 0;
  let _listRequest = 0;
  let _composerChrome = null;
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
  const _subchannelErrors = new Set();
  const _subchannelRequests = new Map();
  let _subchannelSerial = 0;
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
    if (sub.is_readonly || sub.can_send === false || sub.capabilities?.can_send === false) flags.push(`<span class="channel-flag readonly">${esc(_sidebarUiText('channels.read_only', 'Только чтение'))}</span>`);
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
    if (!force && _subchannels.has(channelKey)) return previous;
    const request = ++_subchannelSerial;
    _subchannelRequests.set(channelKey, request);
    try {
      const qs = force ? '?refresh=1' : '';
      const res = await _readChannelList(`/api/channels/${encodeURIComponent(channelKey)}/subchannels${qs}`, 'subchannels');
      if (_subchannelRequests.get(channelKey) !== request) return _subchannels.get(channelKey) || [];
      const items = [...(res.subchannels || [])].sort(_compareChannelEntries);
      _subchannels.set(channelKey, items);
      _subchannelErrors.delete(channelKey);
      return items;
    } catch (_) {
      if (_subchannelRequests.get(channelKey) !== request) return _subchannels.get(channelKey) || [];
      _subchannels.set(channelKey, previous);
      _subchannelErrors.add(channelKey);
      return previous;
    }
  }

  function _renderSubchannels(channelKey) {
    const items = [...(_subchannels.get(channelKey) || [])].sort(_compareChannelEntries);
    if (!_expanded.has(channelKey)) return '';
    const error = _subchannelErrors.has(channelKey) ? _readErrorHtml('subchannels', items.length > 0) : '';
    if (!items.length) {
      return `<div class="subchannel-list" data-parent-ch="${esc(channelKey)}">${error || `<div class="subchannel-empty">${_sidebarUiText('channels.empty_subchannels', 'Подканалов нет')}</div>`}</div>`;
    }
    return `<div class="subchannel-list" data-parent-ch="${esc(channelKey)}">${error}${items.map(sub => {
      const preview = _channelPreviewText(sub.last_message_preview || sub.description || '', 72);
      const unread = sub.unread > 0 ? `<span class="channel-unread">${sub.unread}</span>` : '';
      const pinned = sub.pinned ? _sidebarUiText('channels.pinned_prefix', '📌 ') : '';
      const active = sub.channel_key === _activeKey ? ' active' : '';
      const title = _publicChannelTitle(sub, true);
      const initial = Array.from(title.trim())[0] || '';
      return `<div class="item-card channel-item subchannel-item${active}" data-ch="${esc(sub.channel_key)}">
        <span class="channel-avatar" aria-hidden="true">${esc(initial)}</span>
        <span class="channel-row-copy"><span class="item-title">${pinned}${esc(title)}${_subFlags(sub)}</span>
        ${preview ? `<span class="item-meta">${preview}</span>` : ''}</span>${unread}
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
    const time = _formatChannelMessageTime(msg.created_at, d.received_at);
    return `<div class="message channel-message ${side}"><div class="msg-role">${who}</div>${details}<div class="msg-body">${body}</div>${time ? `<div class="channel-message-time">${time}</div>` : ''}${_renderMessageActions(actions, msg)}</div>`;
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

  function _renderChannelTimeline(messages, actions, isTelegram) {
    let lastDay = '';
    return messages.map(msg => {
      const raw = msg.created_at || (msg.data?.received_at ? Number(msg.data.received_at) * 1000 : null);
      const date = raw ? new Date(raw) : null;
      const day = date && !Number.isNaN(date.getTime()) ? date.toLocaleDateString() : '';
      const divider = day && day !== lastDay
        ? `<div class="channel-date-label">${esc(day)}</div>` : '';
      if (day) lastDay = day;
      return divider + (isTelegram ? _renderTelegramMessage(actions, msg) : _renderGenericChannelMessage(actions, msg));
    }).join('');
  }

  function _publicChannelTitle(item, conversation = false) {
    const title = String(item?.title || '').trim();
    // Transport keys and account addresses belong to routing, not public chrome.
    if (title && title !== item?.channel_key && !title.includes('@') &&
        !/^(?:telegram|email|imap|mail):/i.test(title) && !/^\+?[\d\s()-]{7,}$/.test(title)) return title;
    return _sidebarUiText(conversation ? 'channels.unnamed_conversation' : 'channels.unnamed_channel',
      conversation ? 'Разговор' : 'Канал');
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
      const resource = _publicChannelTitle(root);
      const chat = _publicChannelTitle(sub, true);
      return `${resource} → ${chat}`;
    }
    const root = _findRootChannel(key);
    return _publicChannelTitle(root);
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

  async function _readChannelList(url, field) {
    const response = await fetch(url);
    if (!response.ok) throw new Error('channel_read_failed');
    const data = await response.json();
    if (!data || data.success === false || data.error != null || !Array.isArray(data[field])) {
      throw new Error('channel_read_invalid');
    }
    return data;
  }

  function _readErrorHtml(field, previous = false) {
    const message = field === 'channels'
      ? _sidebarUiText('channels.load_error', 'Не удалось загрузить каналы. Попробуйте ещё раз.')
      : field === 'subchannels'
      ? _sidebarUiText('channels.subchannels_error', 'Не удалось загрузить подканалы. Попробуйте ещё раз.')
      : _sidebarUiText('channels.messages_error', 'Не удалось загрузить сообщения. Попробуйте ещё раз.');
    const cached = previous ? `<br>${esc(_sidebarUiText('channels.previous_list', 'Показан предыдущий список.'))}` : '';
    const variant = field === 'messages' ? 'sidebar-notice-muted' : 'sidebar-notice-muted-body';
    return `<div class="${variant} channel-read-error">
      <div role="alert">${esc(message)}${cached}</div>
      <button class="btn" type="button" data-channel-retry>${esc(_sidebarUiText('channels.retry', 'Повторить'))}</button>
    </div>`;
  }

  function _showReadError(target, field, retry) {
    target.innerHTML = _readErrorHtml(field);
    target.querySelector('[data-channel-retry]').addEventListener('click', async event => {
      event.currentTarget.disabled = true;
      await retry();
    });
  }

  async function load() {
    const list = document.getElementById('channelMgrList');
    if (!list) return;
    const request = ++_listRequest;
    try {
      const cat = document.getElementById('channelCategoryFilter')?.value || '';
      const url = '/api/channels' + (cat ? '?category=' + encodeURIComponent(cat) : '');
      const [chRes, connRes] = await Promise.all([
        _readChannelList(url, 'channels'),
        fetch('/api/channels/connection_status').then(r => r.json()).catch(() => ({})),
      ]);
      if (request !== _listRequest) return;
      const items = chRes.channels || [];
      _rootChannels = items;
      const connMap = {};
      for (const cs of (Array.isArray(connRes?.channels) ? connRes.channels : [])) {
        if (cs) connMap[cs.channel_key] = cs.connection_status;
      }

      const liveKeys = new Set(items.map(ch => String(ch.channel_key || '')));
      for (const key of [..._subchannelSyncMarks.keys()]) {
        if (!liveKeys.has(key)) {
          _subchannelSyncMarks.delete(key);
          _subchannels.delete(key);
          _subchannelErrors.delete(key);
          _subchannelRequests.delete(key);
        }
      }
      for (const ch of items) {
        const key = String(ch.channel_key || '');
        const syncMark = _toNumber(ch.subchannels_synced_at || 0, 0);
        const prevMark = _subchannelSyncMarks.get(key);
        if (prevMark !== syncMark) {
          _subchannels.delete(key);
          _subchannelErrors.delete(key);
          _subchannelRequests.delete(key);
          _subchannelSyncMarks.set(key, syncMark);
        }
      }
      await Promise.all(
        items
          .filter(ch => _expanded.has(ch.channel_key) && !_subchannels.has(ch.channel_key))
          .map(ch => _loadSubchannels(ch.channel_key))
      );
      if (request !== _listRequest) return;

      if (!items.length) {
        list.innerHTML = `<div class="sidebar-notice-muted-body">${_sidebarUiText('channels.none', 'Нет каналов')}</div>`;
        return;
      }

      const groups = new Map();
      for (const ch of items) {
        const connectionStatus = connMap[ch.channel_key];
        const g = connectionStatus === 'ok' || connectionStatus === 'configured'
          ? 'connected' : (ch.category || 'resources');
        if (!groups.has(g)) groups.set(g, []);
        groups.get(g).push(ch);
      }

      let html = '';
      for (const [gkey, chans] of groups) {
        const orderedChans = [...chans].sort(_compareChannelEntries);
        const groupTitle = gkey === 'connected'
          ? _sidebarUiText('channels.connected_group', '') : _catLabel(gkey);
        html += `<div class="channel-group-title"><span>${esc(groupTitle)}</span><button class="channel-add-btn" type="button">${esc(_sidebarUiText('channels.add_channel', '+ Канал'))}</button></div>`;
        html += orderedChans.map(ch => {
          const title = esc(_publicChannelTitle(ch));
          const preview = _channelPreviewText(ch.last_message_preview || ch.description || '', 80);
          const unread = ch.unread > 0 ? `<span class="channel-unread">${ch.unread}</span>` : '';
          const pinned = ch.pinned ? _sidebarUiText('channels.pinned_prefix', '📌 ') : '';
          const dot    = _connDot(connMap[ch.channel_key]);
          const hasSubs = Number(ch.subchannel_count || 0) > 0;
          const expander = hasSubs ? `<button class="channel-expander" data-toggle="${esc(ch.channel_key)}" title="${_expanded.has(ch.channel_key) ? 'collapse' : 'expand'}">${_expanded.has(ch.channel_key) ? '▾' : '▸'}</button>` : '<span class="channel-expander spacer"></span>';
          const active = ch.channel_key === _activeKey ? ' active' : '';
          return `<div class="channel-root">
            <div class="item-card channel-item${active}" data-ch="${esc(ch.channel_key)}" data-root="1">
              ${expander}<span class="channel-root-icon" aria-hidden="true"></span>
              <span class="channel-row-copy"><span class="item-title">${pinned}${title}${dot}</span>
              ${preview ? `<span class="item-meta">${preview}</span>` : ''}</span>${unread}
            </div>
            ${_renderSubchannels(ch.channel_key)}
          </div>`;
        }).join('');
      }
      list.innerHTML = html;
      list.querySelectorAll('.channel-add-btn').forEach(button => {
        button.addEventListener('click', openAddChannelWizard);
      });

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

      list.querySelectorAll('.subchannel-list [data-channel-retry]').forEach(button => {
        button.addEventListener('click', async event => {
          event.preventDefault();
          event.stopPropagation();
          button.disabled = true;
          const key = button.closest('.subchannel-list').dataset.parentCh;
          await _loadSubchannels(key, true);
          await load();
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
    } catch (_) {
      if (request === _listRequest) _showReadError(list, 'channels', load);
    }
  }

  function _syncComposer() {
    if (typeof _activeChannelKey === 'undefined' || !_activeChannelKey) return;
    const button = document.getElementById('sendBtn');
    const hint = document.getElementById('inputHint');
    if (!button) return;
    if (!_composerChrome) _composerChrome = {
      html: button.innerHTML, title: button.title,
      label: button.getAttribute('aria-label'), hint: hint?.textContent || '',
      placeholder: document.getElementById('input')?.placeholder || '',
    };
    const label = _sidebarUiText('channels.approve_send', 'Одобрить отправку');
    button.textContent = label;
    button.title = label;
    button.setAttribute('aria-label', label);
    button.disabled = !_activeChannelCanSend;
    button.classList.remove('processing');
    if (hint) hint.textContent = _sidebarUiText('channels.send_hint', 'Enter — одобрить отправку · Shift+Enter — перенос');
  }

  function _enterChannelView(key, title, canSend) {
    if (typeof workspaceMgr !== 'undefined') workspaceMgr.setComposerContext(key);
    // workspaceMgr observes the active channel while syncing its placeholder.
    // Set it before opening the workspace.
    _activeChannelKey = key;
    _activeChannelCanSend = !!canSend;
    _syncComposer();
    if (typeof workspaceMgr !== 'undefined' && workspaceMgr.open) {
      workspaceMgr.open('channels');
    }
    const messages = document.getElementById('messages');
    if (messages) {
      messages.classList.add('channel-thread');
      messages.classList.remove('telegram-thread');
      messages.querySelectorAll('.feed-entry, .bg-live-entry, .bg-done-entry').forEach(el => el.remove());
    }
    const headerTitle = title || _channelHeaderTitle(key);
    // Hide or adapt the chat input
    const inputArea = document.querySelector('.input-area');
    if (inputArea) {
      inputArea.classList.add('channel-composer');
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
      const {sub, parentKey} = _findSubchannel(key);
      const conversationTitle = sub ? _publicChannelTitle(sub, true) : headerTitle;
      const parentTitle = parentKey ? _publicChannelTitle(_findRootChannel(parentKey)) : '';
      const initial = Array.from(String(conversationTitle).trim())[0] || '';
      overlay.innerHTML = `<div class="channel-view-header">
        <button class="channel-close-btn" id="channelCloseBtn">← ${_sidebarUiText('channels.back_to_chat', 'Лента')}</button>
        <span class="channel-view-avatar" aria-hidden="true">${esc(initial)}</span>
        <span class="channel-view-title">${esc(conversationTitle)}</span>
        ${parentTitle ? `<span class="channel-view-chip">${esc(parentTitle)}</span>` : ''}
        ${!canSend ? `<span class="channel-flag readonly">${esc(_sidebarUiText('channels.read_only', 'Только чтение'))}</span>` : ''}
      </div>`;
      document.getElementById('channelCloseBtn')?.addEventListener('click', () => {
        if (typeof workspaceMgr !== 'undefined' && workspaceMgr.open) {
          workspaceMgr.open('chat');
        } else {
          _exitChannelView();
        }
      });
    }
  }

  function _exitChannelView() {
    if (!_activeChannelKey) return;
    ++_channelRequest;
    if (typeof workspaceMgr !== 'undefined') workspaceMgr.setComposerContext();
    _activeChannelKey = null;
    _activeChannelCanSend = false;
    const button = document.getElementById('sendBtn');
    if (button && _composerChrome) {
      button.innerHTML = _composerChrome.html;
      button.title = _composerChrome.title;
      if (_composerChrome.label === null) button.removeAttribute('aria-label');
      else button.setAttribute('aria-label', _composerChrome.label);
      button.disabled = false;
      const hint = document.getElementById('inputHint');
      if (hint) hint.textContent = _composerChrome.hint;
    }
    const chatPlaceholder = _composerChrome?.placeholder;
    _composerChrome = null;
    if (typeof applyComposerSendButtonState === 'function') {
      applyComposerSendButtonState(typeof streaming !== 'undefined' && streaming ? 'processing' : 'idle');
    }
    // Restore chat input
    const inputArea = document.querySelector('.input-area');
    if (inputArea) {
      inputArea.style.display = '';
      inputArea.classList.remove('channel-composer');
    }
    document.getElementById('messages')?.classList.remove('channel-thread', 'telegram-thread');
    const inp = document.getElementById('input');
    if (inp && chatPlaceholder !== undefined) inp.placeholder = chatPlaceholder;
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
    if (key === 'koan:self') {
      if (typeof workspaceMgr !== 'undefined') workspaceMgr.open('chat');
      else _exitChannelView();
      return;
    }
    const request = ++_channelRequest;
    const messages = document.getElementById('messages');
    const channelList = document.querySelector('.sidebar-scroll') || document.getElementById('channelMgrList');
    const preservedScrollTop = channelList ? channelList.scrollTop : 0;
    if (!messages) return;
    // Determine a human-readable title for the header
    const subInfo = [...(_subchannels.values())].flatMap(v => v || []).find(s => s.channel_key === key);
    const isReadonly = subInfo?.is_readonly ?? false;
    const caps = subInfo?.capabilities || {};
    // can_send defaults to true if not readonly (mirrors server logic)
    const canSend = !isReadonly && subInfo?.can_send !== false && caps.can_send !== false;
    const headerTitle = _channelHeaderTitle(key);
    _enterChannelView(key, headerTitle, canSend);
    messages.innerHTML = `<div class="sidebar-notice-muted">${_sidebarUiText('channels.loading_messages', 'Загрузка…')}</div>`;
    try { await fetch(`/api/channels/${encodeURIComponent(key)}/read`, {method:'POST'}); } catch(_) {}
    if (request !== _channelRequest) return;
    try {
      const [res, actions] = await Promise.all([
        _readChannelList(`/api/channels/${encodeURIComponent(key)}/messages?limit=50`, 'messages'),
        _isKnownSubchannel(key) ? _fetchSubchannelActions(key) : Promise.resolve(null),
      ]);
      if (request !== _channelRequest) return;
      const isTelegram = _isTelegramChannel(key);
      messages.classList.toggle('telegram-thread', isTelegram);
      const msgs = [...(res.messages || [])].sort((left, right) => {
        const tsDiff = _messageSortValue(left) - _messageSortValue(right);
        if (tsDiff) return tsDiff;
        return _toNumber(left?.id || 0, 0) - _toNumber(right?.id || 0, 0);
      });
      if (!msgs.length) {
        messages.innerHTML = `${_renderActionBar(actions)}<div class="channel-empty-state">${esc(canSend
          ? _sidebarUiText('channels.empty_messages', 'Здесь появятся сообщения. Напишите первое сообщение ниже.')
          : _sidebarUiText('channels.empty_messages_readonly', 'Здесь появятся сообщения.'))}</div>`;
        messages.querySelectorAll('.channel-action-btn[data-action]').forEach(btn => {
          btn.addEventListener('click', async () => {
            await _runSubchannelAction(key, btn.dataset.action);
          });
        });
        return;
      }
      messages.innerHTML = _renderActionBar(actions) + _renderChannelTimeline(msgs, actions, isTelegram);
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
          if (request === _channelRequest) channelList.scrollTop = preservedScrollTop;
        });
      }
    } catch (_) {
      if (request === _channelRequest) {
        _showReadError(messages, 'messages', () => _openChannel(key));
      }
    }
  }

  function openAddChannelWizard() {
    if (typeof onboardingMgr !== 'undefined' && typeof onboardingMgr.openPanel === 'function') {
      onboardingMgr.wizardStep = 2;
      onboardingMgr.openPanel();
      if (!onboardingMgr.state) onboardingMgr.load();
      if (typeof connectionMgr !== 'undefined') connectionMgr.load();
      return;
    }
    if (typeof connectionMgr !== 'undefined' && typeof switchTab === 'function'
        && typeof isUiDeveloperToolsEnabled === 'function' && isUiDeveloperToolsEnabled()) {
      switchTab('connections');
      if (typeof connectionMgr.load === 'function') connectionMgr.load();
    }
  }

  return {
    load,
    openChannel: _openChannel,
    openAddChannelWizard,
    activeChannelKey: () => typeof _activeChannelKey === 'undefined' ? null : _activeChannelKey,
    exitChannelView: _exitChannelView,
    syncComposer: _syncComposer,
  };
})();

if (typeof window !== 'undefined') {
  Object.assign(window, {insightMgr, satMgr, connectionMgr, resourceGraphMgr, identityGraphMgr, channelsMgr});
}
