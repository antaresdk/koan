// Registry labels may still carry legacy decorative emoji. Only presentation
// labels go through this helper; titles, messages and provider icons stay intact.
function _mgrLabel(value, fallback = '') {
  if (typeof value !== 'string') return value ?? fallback;
  return value.replace(/^(?:\p{Extended_Pictographic}[\uFE0F\u200D]*\s*)+/u, '') || fallback;
}

function _mgrChipKind(value) {
  return typeof value === 'string' && /^[a-z][a-z0-9_-]*$/i.test(value) ? value : '';
}

﻿// ═══════════════════════════════════════════════════
//  Stack Manager (unified view of all stacks)
// ═══════════════════════════════════════════════════
function _mgrEntityUi() {
  return typeof getUiEntityUiConfig === 'function' ? (getUiEntityUiConfig() || {}) : {};
}

function _mgrStatusConfig(status) {
  return typeof getUiEntityStatusConfig === 'function' ? (getUiEntityStatusConfig(status) || {}) : {};
}

function _mgrPriorityConfig(priority) {
  return typeof getUiEntityPriorityConfig === 'function' ? (getUiEntityPriorityConfig(priority) || {}) : {};
}

function _mgrStatusOrder(status, fallback = 9) {
  const order = _mgrStatusConfig(status).order;
  return typeof order === 'number' ? order : fallback;
}

function _mgrPriorityOrder(priority, fallback = 1) {
  const order = _mgrPriorityConfig(priority).order;
  return typeof order === 'number' ? order : fallback;
}

function _mgrStatusText(status, variant = 'label') {
  const cfg = _mgrStatusConfig(status);
  return (variant === 'code' ? cfg.code_label : cfg.label) || status || '';
}

function _mgrPriorityText(priority, variant = 'code') {
  const cfg = _mgrPriorityConfig(priority);
  if (variant === 'badge') return cfg.badge_label || '';
  if (variant === 'select') return cfg.select_label || priority || '';
  return cfg.code_label || priority || '';
}

function _mgrBalanceLabel(level, fallback = '') {
  return (typeof getUiBalanceLevelConfig === 'function' ? getUiBalanceLevelConfig(level)?.label : null) || fallback;
}

function _mgrActionLabel(key, fallback) {
  return _mgrLabel(_mgrEntityUi().action_labels?.[key], fallback);
}

function _mgrMessage(key, fallback) {
  return _mgrEntityUi().messages?.[key] || fallback;
}

function _mgrUiConfig() {
  return typeof getUiManagersConfig === 'function' ? (getUiManagersConfig() || {}) : {};
}

function _mgrUiPath(path) {
  return path.split('.').reduce((acc, key) => (
    acc && typeof acc === 'object' ? acc[key] : undefined
  ), _mgrUiConfig());
}

function _mgrUiText(path, fallback) {
  const value = _mgrUiPath(path);
  return _mgrLabel(value, fallback);
}

function _mgrUiFmt(path, fallback, vars = {}) {
  const template = _mgrUiText(path, fallback);
  if (typeof template !== 'string') return template;
  return template.replace(/\{(\w+)\}/g, (_, key) => (
    vars[key] == null ? '' : String(vars[key])
  ));
}

function _mgrUiError(message) {
  return _mgrUiFmt('common.error_prefix', 'Ошибка: {message}', {message});
}

function _mgrCommonText(key, fallback) {
  return _mgrUiText(`common.${key}`, fallback);
}

function _mgrControlIcon(key, fallback) {
  return _mgrUiPath(`common.control_icons.${key}`) || fallback;
}

function _mgrDestructiveAction() {
  return _mgrUiPath('common.destructive_action') || {};
}

function _mgrArmDeleteButton(btn, confirmTitle) {
  const cfg = _mgrDestructiveAction();
  if (typeof armConfirmButton !== 'function') return false;
  return armConfirmButton(btn, {
    defaultLabel: _mgrActionLabel('delete_title', 'Удалить'),
    confirmLabel: 'Подтвердить',
    timeoutMs: cfg.timeout_ms || 3000,
    defaultTitle: _mgrActionLabel('delete_title', 'Удалить'),
    confirmTitle,
  });
}

function _mgrReviewTypeLabel(reviewType) {
  return _mgrUiText(`review.type_labels.${reviewType}`, _mgrUiText('review.type_labels.default', 'Задача'));
}

function _mgrEntityTemplateValue(fieldName, fieldDef, typeId) {
  const fieldType = typeof fieldDef?.type === 'string' ? fieldDef.type : 'string';
  if (typeId === 'resources') {
    if (fieldName === 'requires_auth' || fieldName === 'enabled') return true;
    if (fieldName === 'app_packages') return [];
  }
  if (fieldType === 'boolean') return false;
  if (fieldType === 'integer' || fieldType === 'number') return 0;
  if (fieldType === 'array' || fieldType === 'list') return [];
  if (fieldType === 'object') return {};
  return '';
}

function _mgrEntityCreateTemplate(typeDef, typeId) {
  const schema = typeDef && typeof typeDef.schema === 'object' ? typeDef.schema : null;
  if (schema && Object.keys(schema).length) {
    const data = {};
    Object.entries(schema).forEach(([fieldName, fieldDef]) => {
      data[fieldName] = _mgrEntityTemplateValue(fieldName, fieldDef, typeId);
    });
    return data;
  }
  if (typeId === 'resources') {
    return {
      domain: '',
      service_type: '',
      label: '',
      url: '',
      inbox_url: '',
      credential_service: '',
      requires_auth: true,
      shared_auth_group: '',
      app_label: '',
      app_package: '',
      app_packages: [],
      notes: '',
      enabled: true,
    };
  }
  return {};
}

function _mgrUserReqConfig() {
  return typeof getUiUserRequestConfig === 'function' ? (getUiUserRequestConfig() || {}) : {};
}

function _mgrUserReqSource(sourceType) {
  return _mgrUserReqConfig().source_types?.[sourceType] || _mgrUserReqConfig().source_types?.default || {};
}

function _mgrUserReqStatus(status) {
  const key = status === 'pending' ? 'pending' : 'answered';
  return _mgrUserReqConfig().statuses?.[key] || {};
}

function _mgrUserReqLabel(key, fallback) {
  return _mgrLabel(_mgrUserReqConfig().labels?.[key], fallback);
}

function _mgrUserReqAction(key, fallback) {
  return _mgrLabel(_mgrUserReqConfig().actions?.[key], fallback);
}

function _mgrUserReqDecisionLabel(key, fallback) {
  return _mgrUserReqConfig().decision_labels?.[key] || fallback;
}

function _mgrUserReqMessage(key, fallback) {
  return _mgrUserReqConfig().messages?.[key] || fallback;
}

function _mgrStatusOptions(listKey, selectedValue, fallbackList, variant = 'label') {
  const configured = typeof getUiEntityEnumList === 'function' ? getUiEntityEnumList(listKey) : [];
  const statuses = configured.length ? configured : fallbackList;
  return statuses.map(status => `<option value="${status}" ${selectedValue===status?'selected':''}>${esc(_mgrStatusText(status, variant))}</option>`).join('');
}

function _mgrPriorityOptions(selectedValue) {
  return ['high', 'normal', 'low']
    .map(priority => `<option value="${priority}" ${selectedValue===priority?'selected':''}>${esc(_mgrPriorityText(priority, 'select'))}</option>`)
    .join('');
}

const stackMgr = {
  data: null,        // full status from /api/stacks
  expandedStack: null, // currently expanded stack mode
  expandedItems: [],   // items of expanded stack
  itemFilter: '',      // status filter for items

  async load() {
    const list = document.getElementById('stackMgrList');
    if (list && !this.data) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>`;
    }
    try {
      const r = await fetch('/api/stacks');
      const d = await r.json();
      this.data = d;
      this.render();
      this._updateBadge();
    } catch(e) { console.error('stackMgr.load', e); }
  },

  _updateBadge() {
    const bb = document.getElementById('stacksBalanceBadge');
    if (!bb || !this.data) return;
    const bl = this.data.balance_level || 'light';
    const tp = this.data.total_pending || 0;
    bb.className = 'balance-badge ' + bl;
    const balanceLabel = _mgrBalanceLabel(bl, bl);
    bb.textContent = tp > 0 ? `${balanceLabel} (${tp})` : balanceLabel;
  },

  render() {
    const list = document.getElementById('stackMgrList');
    if (!this.data || !this.data.stacks) {
      list.innerHTML = `<div class="mgr-empty">${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>`;
      return;
    }
    const stacks = this.data.stacks;
    const order = this.data.queue_order || Object.keys(stacks);

    // ── Idle power control bar ──
    const P = this.data.idle_power || 0.1;
    const pPct = Math.round(P * 100);
    const lastChain = this.data.last_chain_sec || 0;
    const lastPause = this.data.last_pause_sec || 0;
    const powerLabel = _mgrUiText('stack.power_label', 'Мощность');
    const powerInfo = _mgrUiFmt('stack.power_info', 'Цепочка: {chain}с · Пауза: {pause}с · Формула: N×(1-P)/P', {
      chain: lastChain,
      pause: lastPause,
    });
    let html = `<div class="stack-power-bar">
      <div class="power-row">
        <span class="power-label">${esc(powerLabel)}</span>
        <input type="range" class="power-slider" min="1" max="100" value="${pPct}"
          oninput="stackMgr._powerPreview(this.value)"
          onchange="stackMgr.setPower(this.value)">
        <span class="power-value" id="powerValueLabel">${pPct}%</span>
      </div>
      <div class="power-info" id="powerInfo">
        ${esc(powerInfo)}
      </div>
    </div>`;

    // Balancer summary bar
    html += `<div class="stack-balancer-bar">
      <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.cycles', 'Циклы'))}: <b>${this.data.cycle_counter||0}</b></span>
      <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.dispatch', 'Диспатч'))}: <b>${this.data.dispatch_counter||0}</b></span>
      <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.consecutive_reflects', 'Подряд'))}: <b>${this.data.consecutive_reflects||0}</b></span>
    </div>`;

    const strategy = this.data.current_strategy || {};
    const counters = this.data.research_counters || {};
    if (strategy.focus_mode || Object.keys(counters).length) {
      html += `<div class="stack-balancer-bar stack-strategy-bar">
        ${strategy.focus_mode ? `<span class="stack-bal-item">${esc(_mgrUiText('stack.summary.focus', 'Фокус'))}: <b>${esc(strategy.focus_mode)}</b></span>` : ''}
        ${strategy.study_bias ? `<span class="stack-bal-item">${esc(_mgrUiText('stack.summary.bias', 'Смещение'))}: <b>${esc(strategy.study_bias)}</b></span>` : ''}
        <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.topics', 'Темы'))}: <b>${(strategy.reflection_topics||[]).length}</b></span>
        <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.profiles', 'Профили'))}: <b>${counters.resource_profiles||0}</b></span>
        <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.observations', 'Наблюдения'))}: <b>${counters.resource_observations||0}</b></span>
      </div>`;
      if (strategy.rationale) {
        html += `<div class="mgr-empty stack-strategy-reason">${esc(strategy.rationale)}</div>`;
      }
    }

    // Render each stack in order, then any not in order
    const rendered = new Set();
    const allModes = [...order, ...Object.keys(stacks).filter(m => !order.includes(m))];

    for (const mode of allModes) {
      if (rendered.has(mode)) continue;
      rendered.add(mode);
      const s = stacks[mode];
      if (!s) continue;
      const isExpanded = this.expandedStack === mode;
      const pending = s.pending || 0;
      const total = s.item_count != null ? s.item_count : (s.has_items ? 0 : '-');
      const weight = s.type === 'weighted' ? `${(s.weight*100).toFixed(0)}%` : '';
      const interval = s.type === 'periodic' ? `${s.interval}c` : '';
      const minSec = s.min_seconds || 0;
      const minSecLabel = minSec > 0 ? stackMgr._fmtSeconds(minSec) : '';
      const enabledCls = s.enabled ? '' : ' stack-disabled';
      const expandIcon = s.has_items
        ? (isExpanded
          ? _mgrControlIcon('expand_expanded', '▾')
          : _mgrControlIcon('expand_collapsed', '▸'))
        : '';
      const metaPrimary = s.has_items
        ? _mgrUiFmt('stack.meta.total', 'Всего: {count}', {count: total})
        : _mgrUiFmt('stack.meta.runs', 'Запусков: {count}', {count: s.run_count || 0});
      const metaPending = s.has_items && pending > 0
        ? _mgrUiFmt('stack.meta.pending_suffix', ' · Ожидают: {count}', {count: pending})
        : '';

      // Fill bar for stacks with items
      let fillBar = '';
      if (s.has_items && s.item_count > 0) {
        const pct = pending > 0 ? Math.min(100, Math.round((pending / s.item_count) * 100)) : 0;
        fillBar = `<progress class="stack-fill-bar" value="${pct}" max="100" aria-label="${esc(`Доля ожидающих элементов: ${pending} из ${s.item_count}`)}"></progress>`;
      }

      html += `<div class="stack-card${enabledCls}" onclick="stackMgr.toggleExpand('${mode}')">
        <div class="stack-card-header">
          <span class="stack-expand-icon">${expandIcon}</span>
          <span class="stack-icon">${esc(s.icon || '')}</span>
          <button type="button" class="stack-title mgr-title-button">${esc(s.title||mode)}</button>
          <span class="stack-pending">${pending > 0 ? pending : ''}</span>
          ${weight ? `<span class="stack-weight" title="${esc(_mgrUiText('stack.titles.weight', 'Вес'))}">${weight}</span>` : ''}
          ${interval ? `<span class="stack-interval" title="${esc(_mgrUiText('stack.titles.interval', 'Интервал (циклы)'))}" onclick="event.stopPropagation();stackMgr.editTiming('${mode}', ${s.interval}, ${minSec})">${interval}</span>` : ''}
          ${minSecLabel ? `<span class="stack-min-sec" title="${esc(_mgrUiText('stack.titles.min_pause', 'Мин. пауза между запусками'))}" onclick="event.stopPropagation();stackMgr.editTiming('${mode}', ${s.interval}, ${minSec})">⏱${minSecLabel}</span>` : ''}
          <span class="stack-type-badge ${s.type}">${s.type === 'periodic' ? 'T' : 'W'}</span>
          <span class="stack-actions">
            <button type="button" role="switch" aria-checked="${!!s.enabled}" class="koan-toggle${s.enabled ? ' on' : ''}" onclick="event.stopPropagation();stackMgr.toggleEnable('${mode}')" title="${esc(s.enabled ? _mgrUiText('stack.titles.disable', 'Выключить') : _mgrUiText('stack.titles.enable', 'Включить'))}"></button>
          </span>
        </div>
        ${fillBar}
        <div class="stack-meta">
          ${esc(metaPrimary)}${esc(metaPending)}
        </div>
      </div>`;

      // Expanded: show items
      if (isExpanded && s.has_items) {
        html += `<div class="stack-items-panel">
          <div class="stack-items-toolbar">
            <button class="btn btn-primary" onclick="event.stopPropagation();stackMgr.showCreateItem('${mode}')">+</button>
            <select class="stack-item-filter" onchange="stackMgr.itemFilter=this.value;stackMgr.renderItems('${mode}')">
              <option value="">${esc(_mgrUiText('stack.meta.all_statuses', 'Все'))}</option>
              ${_mgrStatusOptions('stack_item_filter_statuses', this.itemFilter, ['pending', 'in_progress', 'done', 'failed', 'paused'], 'label')}
            </select>
            <button class="btn btn-danger" onclick="event.stopPropagation();stackMgr.clearDone('${mode}')">${esc(_mgrActionLabel('clear_done', 'Clear'))}</button>
          </div>
          <div class="stack-items-list" id="stackItems_${mode}"></div>
        </div>`;
      }
    }

    list.innerHTML = html;

    // If expanded, load items
    if (this.expandedStack) {
      this.loadItems(this.expandedStack);
    }
  },

  async toggleExpand(mode) {
    if (this.expandedStack === mode) {
      this.expandedStack = null;
      this.expandedItems = [];
      this.itemFilter = '';
      this.render();
    } else {
      this.expandedStack = mode;
      this.itemFilter = '';
      this.render();
    }
  },

  async loadItems(mode) {
    try {
      const r = await fetch(`/api/stacks/${encodeURIComponent(mode)}/items`);
      const d = await r.json();
      this.expandedItems = d.items || [];
      this.renderItems(mode);
    } catch(e) { console.error('stackMgr.loadItems', e); }
  },

  renderItems(mode) {
    const container = document.getElementById('stackItems_' + mode);
    if (!container) return;
    let items = this.expandedItems;
    if (this.itemFilter) items = items.filter(i => i.status === this.itemFilter);
    // Sort: in_progress first, then pending by priority, then rest
    items.sort((a,b) => _mgrStatusOrder(a.status) - _mgrStatusOrder(b.status) || _mgrPriorityOrder(a.priority) - _mgrPriorityOrder(b.priority));
    if (!items.length) {
      container.innerHTML = `<div class="mgr-empty">${esc(_mgrMessage('no_items', 'Нет элементов'))}</div>`;
      return;
    }
    container.innerHTML = items.map(i => {
      return `<div class="mgr-row" ondblclick="stackMgr.showEditItem('${mode}', ${i.id})">
        <span class="mgr-id">#${i.id}</span>
        <span class="mgr-title">${esc(i.title||i.description||'')}</span>
        <span class="chip-status mgr-chip ${_mgrChipKind(i.priority||'')}">${esc(_mgrPriorityText(i.priority, 'code'))}</span>
        <span class="chip-status mgr-chip ${_mgrChipKind(i.status||'')}">${esc(_mgrStatusText(i.status, 'code'))}</span>
        <span class="mgr-actions">
          <button class="btn btn-ghost mgr-btn" onclick="event.stopPropagation();stackMgr.showEditItem('${mode}', ${i.id})" title="${esc(_mgrActionLabel('edit_title', 'Редактировать'))}">${esc(_mgrActionLabel('edit_title', 'Редактировать'))}</button>
          <button class="btn btn-ghost mgr-btn" onclick="event.stopPropagation();stackMgr.delItem('${mode}', ${i.id}, this)" title="${esc(_mgrActionLabel('delete_title', 'Удалить'))}">${esc(_mgrActionLabel('delete_title', 'Удалить'))}</button>
        </span>
      </div>`;
    }).join('');
  },

  showEditItem(mode, id) {
    const item = this.expandedItems.find(i => i.id === id);
    if (!item) return;
    this._itemModal(`${mode} #${id}`, {
      title: item.title||'', description: item.description||'',
      priority: item.priority||'normal', status: item.status||'pending'
    }, async (vals) => {
      await fetch('/api/stacks/item/update', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({mode, id, title:vals.title, description:vals.description, priority:vals.priority, status:vals.status})});
      this.loadItems(mode);
      this.load(); // refresh counts
    }, true);
  },

  showCreateItem(mode) {
    // Create item uses the stack's add() via task_create for task stack
    // or generic endpoint
    if (mode === 'task') {
      // Reuse task create API
      this._itemModal(_mgrUiText('stack.create_item_title', 'Новый элемент — task'), {title:'', description:'', priority:'normal'}, async (vals) => {
        await fetch('/api/tasks/create', {method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({title:vals.title, description:vals.description, priority:vals.priority})});
        this.loadItems(mode);
        this.load();
      });
    } else {
      showToast(_mgrUiText('stack.create_only_task_stack', 'Создание элементов доступно только для стека задач'), 'info');
    }
  },

  async delItem(mode, id, btn) {
    if (_mgrArmDeleteButton(btn, _mgrActionLabel('confirm_delete_title', 'Нажмите ещё раз'))) return;
    try {
      const r = await fetch('/api/stacks/item/delete', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({mode, id})});
      if (!r.ok) { showToast(_mgrCommonText('error_delete', 'Ошибка удаления'), 'error'); return; }
      this.loadItems(mode);
      this.load();
      showToast(_mgrUiFmt('stack.item_deleted', 'Элемент #{id} удалён', {id}), 'success');
    } catch(e) { showToast(_mgrUiError(e), 'error'); }
  },

  async clearDone(mode) {
    const done = this.expandedItems.filter(i => i.status === 'done' || i.status === 'failed');
    if (!done.length) return showToast(_mgrMessage('no_completed', 'Нет завершённых'), 'info');
    for (const i of done) {
      await fetch('/api/stacks/item/delete', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({mode, id:i.id})});
    }
    this.loadItems(mode);
    this.load();
    showToast(_mgrUiFmt('stack.deleted_count', 'Удалено {count}', {count: done.length}), 'success');
  },

  async toggleEnable(mode) {
    try {
      await fetch('/api/stacks/toggle', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({mode})});
      this.load();
    } catch(e) { showToast(_mgrUiError(e), 'error'); }
  },

  editTiming(mode, currentInterval, currentMinSec) {
    const m = document.createElement('div');
    m.className = 'mgr-modal';
    m.innerHTML = `<div class="modal-body">
      <h3>${esc(_mgrUiFmt('stack.timing_modal.title', 'Тайминг — {mode}', {mode}))}</h3>
      <label>${esc(_mgrUiText('stack.timing_modal.interval_label', 'Интервал (циклы)'))}</label>
      <input type="number" id="_intVal" value="${currentInterval}" min="0" max="1440" step="1">
      <div class="modal-hint">${esc(_mgrUiText('stack.timing_modal.interval_hint', '0 = взвешенный режим (без таймера), >0 = периодический'))}</div>
      <label class="mgr-label-spaced">${esc(_mgrUiText('stack.timing_modal.min_pause_label', 'Мин. пауза (секунды)'))}</label>
      <input type="number" id="_minSecVal" value="${currentMinSec}" min="0" max="86400" step="60">
      <div class="modal-hint">${esc(_mgrUiText('stack.timing_modal.min_pause_hint', 'Минимальное реальное время между запусками. 0 = без ограничения'))}</div>
      <div class="modal-actions">
        <button class="btn btn-default" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn btn-primary" id="_intSave">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
      </div>
    </div>`;
    document.body.appendChild(m);
    m.querySelector('#_intSave').onclick = async () => {
      const interval = parseInt(m.querySelector('#_intVal').value) || 0;
      const minSec = parseFloat(m.querySelector('#_minSecVal').value) || 0;
      try {
        await fetch('/api/stacks/interval', {method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({mode, interval, min_seconds: minSec})});
        m.remove();
        this.load();
        showToast(_mgrUiFmt('stack.timing_saved', '{mode}: интервал {interval}c, пауза {seconds}с', {
          mode,
          interval,
          seconds: minSec,
        }), 'success');
      } catch(e) { showToast(_mgrUiError(e), 'error'); }
    };
    m.addEventListener('click', (e) => { if (e.target === m) m.remove(); });
    m.querySelector('#_intVal').focus();
  },

  _powerPreview(val) {
    const label = document.getElementById('powerValueLabel');
    if (label) label.textContent = val + '%';
    const info = document.getElementById('powerInfo');
    if (info) {
      const p = val / 100;
      const n = this.data ? (this.data.last_chain_sec || 0) : 0;
      const pause = p >= 1 ? 0 : (n > 0 ? Math.round(n * (1 - p) / p) : 0);
      info.textContent = _mgrUiFmt('stack.power_preview', 'Цепочка: {chain}с · Пауза: ~{pause}с · P={value}%', {
        chain: n,
        pause,
        value: val,
      });
    }
  },

  async setPower(val) {
    const power = Math.max(1, Math.min(100, parseInt(val))) / 100;
    try {
      await fetch('/api/power', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({power})});
      this.load();
      showToast(_mgrUiFmt('stack.power_saved', 'Мощность: {value}%', {value: Math.round(power * 100)}), 'success');
    } catch(e) { showToast(_mgrUiError(e), 'error'); }
  },

  _fmtSeconds(sec) {
    if (sec >= 3600) return Math.round(sec / 3600) + _mgrUiText('common.time_units.hours', 'ч');
    if (sec >= 60) return Math.round(sec / 60) + _mgrUiText('common.time_units.minutes', 'м');
    return Math.round(sec) + _mgrUiText('common.time_units.seconds', 'с');
  },

  showWeights() {
    if (!this.data) return;
    const weights = this.data.weights || {};
    const stacks = this.data.stacks || {};
    const m = document.createElement('div');
    m.className = 'mgr-modal';
    let rows = '';
    let skipped = 0;
    for (const [mode, w] of Object.entries(weights)) {
      const s = stacks[mode] || {};
      // Скрываем режимы, для которых вес не влияет на выбор:
      //  • выключенные тоглом (enabled=false)
      //  • периодические (interval>0) — выбираются по таймеру, не по весу
      if (s.enabled === false) { skipped++; continue; }
      if ((s.interval || 0) > 0) { skipped++; continue; }
      const icon = s.icon || '';
      const title = s.title || mode;
      rows += `<div class="weight-row">
        <span>${icon} ${esc(title)}</span>
        <input type="number" id="_w_${mode}" value="${(w*100).toFixed(1)}" min="0" max="80" step="1" class="stack-weight-input">
        <span>%</span>
      </div>`;
    }
    const skippedNote = skipped > 0
      ? `<div class="stack-weights-skipped">${esc(_mgrUiText('stack.weights_modal.skipped', 'Скрыто (выключены или работают по интервалу): ' + skipped))}</div>`
      : '';
    m.innerHTML = `<div class="modal-body">
      <h3>${esc(_mgrUiText('stack.weights_modal.title', 'Веса стеков'))}</h3>
      <div class="stack-weights-hint">${esc(_mgrUiText('stack.weights_modal.hint', 'Сумма должна быть ~100%'))}</div>
      ${rows}
      ${skippedNote}
      <div class="modal-actions">
        <button class="btn btn-default" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn btn-primary" id="_wsave">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
      </div>
    </div>`;
    document.body.appendChild(m);
    m.querySelector('#_wsave').onclick = async () => {
      const newW = {};
      // Отправляем только те веса, которые реально присутствуют в модалке
      // (выключенные и периодические сохраняют свой прежний вес на бэкенде).
      for (const mode of Object.keys(weights)) {
        const el = m.querySelector('#_w_' + mode);
        if (!el) continue;
        newW[mode] = parseFloat(el.value) / 100;
      }
      await fetch('/api/stacks/weights', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({weights:newW})});
      m.remove();
      this.load();
      showToast(_mgrUiText('stack.weights_updated', 'Веса обновлены'), 'success');
    };
    m.addEventListener('click', (e) => { if (e.target === m) m.remove(); });
  },

  _itemModal(title, vals, onSave, showStatus=false) {
    const m = document.createElement('div');
    m.className = 'mgr-modal';
    m.innerHTML = `<div class="modal-body">
      <h3>${esc(title)}</h3>
      <label>${esc(_mgrCommonText('title_label', 'Название'))}</label><input id="_sit" value="${esc(vals.title)}">
      <label>${esc(_mgrCommonText('description_label', 'Описание'))}</label><textarea id="_sid" rows="3">${esc(vals.description)}</textarea>
      <label>${esc(_mgrCommonText('priority_label', 'Приоритет'))}</label><select id="_sip">${_mgrPriorityOptions(vals.priority)}</select>
      ${showStatus ? `<label>${esc(_mgrCommonText('status_label', 'Статус'))}</label><select id="_sis">${_mgrStatusOptions('stack_item_edit_statuses', vals.status, ['pending', 'in_progress', 'paused', 'done', 'failed'], 'code')}</select>` : ''}
      <div class="modal-actions">
        <button class="btn btn-default" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn btn-primary" id="_sisave">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
      </div>
    </div>`;
    document.body.appendChild(m);
    m.querySelector('#_sisave').onclick = () => {
      const r = {title:m.querySelector('#_sit').value, description:m.querySelector('#_sid').value, priority:m.querySelector('#_sip').value};
      if (showStatus) r.status = m.querySelector('#_sis').value;
      m.remove();
      onSave(r);
    };
    m.addEventListener('click', (e) => { if (e.target === m) m.remove(); });
    m.querySelector('#_sit').focus();
  }
};

// ═══════════════════════════════════════════════════
//  Autonomy Manager — feature flags for hidden processing
//
//  Phase 4: All processing that goes to LLM (autonomy phases 1, 5–8, 9–13)
//  is normally invisible. This panel exposes them as toggles in the
//  balancer view, grouped by category, so the operator can see and
//  configure when each circuit will fire and whose model will handle it.
// ═══════════════════════════════════════════════════
const autonomyMgr = {
  flags: [],

  async load() {
    const list = document.getElementById('autonomyMgrList');
    if (!list) return;
    if (!this.flags.length) {
      list.innerHTML = '<div class="mgr-loading"><span class="mgr-spinner"></span> Загрузка...</div>';
    }
    try {
      const r = await fetch('/api/feature_flags');
      const d = await r.json();
      this.flags = Array.isArray(d.flags) ? d.flags : [];
      this.render();
    } catch (e) {
      console.error('autonomyMgr.load', e);
      list.innerHTML = '<div class="mgr-empty">Не удалось загрузить контуры автономии</div>';
    }
  },

  render() {
    const list = document.getElementById('autonomyMgrList');
    if (!list) return;
    if (!this.flags.length) {
      list.innerHTML = '<div class="mgr-empty">Контуры автономии не зарегистрированы</div>';
      return;
    }
    const groups = {};
    for (const f of this.flags) {
      const cat = f.category || 'other';
      if (!groups[cat]) groups[cat] = [];
      groups[cat].push(f);
    }
    const catLabels = {
      perception: 'Перцепция',
      world_model: 'Модель мира',
      infra: 'Инфраструктура',
      other: 'Прочее',
    };
    let html = '';
    for (const cat of Object.keys(groups)) {
      html += `<div class="autonomy-group">
        <div class="autonomy-group-title">${esc(catLabels[cat] || cat)}</div>`;
      for (const f of groups[cat]) {
        const onCls = f.enabled ? ' on' : '';
        const subtitle = f.description ? `<div class="autonomy-desc">${esc(f.description)}</div>` : '';
        html += `<div class="stack-card autonomy-card${f.enabled ? ' enabled' : ''}">
          <div class="stack-header autonomy-header">
            <div class="autonomy-description">
              <div class="stack-name autonomy-name">${esc(f.label || f.key)}</div>
              ${subtitle}
            </div>
            <button type="button" role="switch" aria-checked="${!!f.enabled}" class="koan-toggle${onCls}" onclick="autonomyMgr.toggle('${esc(f.key)}', ${!f.enabled})" title="${f.enabled ? 'Выключить' : 'Включить'}"></button>
          </div>
        </div>`;
      }
      html += '</div>';
    }
    list.innerHTML = html;
  },

  async toggle(key, enabled) {
    try {
      const r = await fetch('/api/feature_flags', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key, enabled }),
      });
      const d = await r.json();
      if (d.error) {
        console.error('autonomyMgr.toggle', d.error);
        return;
      }
      // Optimistic local update + reload to confirm.
      const f = this.flags.find(x => x.key === key);
      if (f) f.enabled = !!enabled;
      this.render();
    } catch (e) {
      console.error('autonomyMgr.toggle', e);
    }
  },
};

// ═══════════════════════════════════════════════════
//  Task Manager
// ═══════════════════════════════════════════════════
const taskMgr = {
  tasks: [],
  async load() {
    const list = document.getElementById('taskMgrList');
    if (list && !this.tasks.length) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>`;
    }
    try {
      const r = await fetch('/api/tasks');
      const d = await r.json();
      this.tasks = d.tasks || [];
      this.render();
    } catch(e) { console.error('taskMgr.load', e); }
  },
  render() {
    const list = document.getElementById('taskMgrList');
    const filter = document.getElementById('taskFilterStatus')?.value || '';
    let tasks = this.tasks;
    if (filter) tasks = tasks.filter(t => t.status === filter);
    // Sort: in_progress first, then pending by priority, then done/failed
    tasks.sort((a,b) => _mgrStatusOrder(a.status) - _mgrStatusOrder(b.status) || _mgrPriorityOrder(a.priority) - _mgrPriorityOrder(b.priority));
    if (!tasks.length) { list.innerHTML = `<div class="mgr-empty">${esc(_mgrMessage('no_tasks', 'Нет задач'))}</div>`; return; }
    list.innerHTML = tasks.map(t => {
      return `<div class="mgr-row" ondblclick="taskMgr.showEdit(${t.id})">
        <span class="mgr-id">#${t.id}</span>
        <span class="mgr-title">${esc(t.title||'')}</span>
        <span class="chip-status mgr-chip ${_mgrChipKind(t.priority||'')}">${esc(_mgrPriorityText(t.priority, 'code'))}</span>
        <span class="chip-status mgr-chip ${_mgrChipKind(t.status||'')}">${esc(_mgrStatusText(t.status, 'code'))}</span>
        <span class="mgr-actions">
          <button class="btn btn-ghost mgr-btn" onclick="event.stopPropagation();taskMgr.showEdit(${t.id})" title="${esc(_mgrActionLabel('edit_title', 'Редактировать'))}">${esc(_mgrActionLabel('edit_title', 'Редактировать'))}</button>
          <button class="btn btn-ghost mgr-btn" onclick="event.stopPropagation();taskMgr.del(${t.id}, this)" title="${esc(_mgrActionLabel('delete_title', 'Удалить'))}">${esc(_mgrActionLabel('delete_title', 'Удалить'))}</button>
        </span>
      </div>`;
    }).join('');
  },
  showCreate() {
    this._modal(_mgrUiText('task.create_title', 'Новая задача'), {title:'', description:'', priority:'normal'}, async (vals) => {
      await fetch('/api/tasks/create', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({title:vals.title, description:vals.description, priority:vals.priority})});
      this.load();
    });
  },
  showEdit(id) {
    const t = this.tasks.find(x => x.id === id);
    if (!t) return;
    this._modal(_mgrUiFmt('task.edit_title', 'Задача #{id}', {id}), {title:t.title||'', description:t.description||'', priority:t.priority||'normal', status:t.status||'pending'}, async (vals) => {
      await fetch('/api/tasks/update', {method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({id, title:vals.title, description:vals.description, priority:vals.priority, status:vals.status})});
      this.load();
    }, true);
  },
  async del(id, btn) {
    if (_mgrArmDeleteButton(btn, _mgrActionLabel('confirm_delete_title', 'Нажмите ещё раз'))) return;
    try {
      const r = await fetch('/api/tasks/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id})});
      if (!r.ok) { showToast(_mgrCommonText('error_delete', 'Ошибка удаления'), 'error'); return; }
      this.load();
      showToast(_mgrUiFmt('task.deleted', 'Задача #{id} удалена', {id}), 'success');
    } catch(e) { showToast(_mgrUiError(e), 'error'); }
  },
  async clearDone(btn) {
    const done = this.tasks.filter(t => t.status === 'done' || t.status === 'failed');
    if (!done.length) return showToast(_mgrMessage('no_completed_tasks', 'Нет завершённых задач'), 'info');
    if (btn && !btn.dataset.confirmed) {
      btn.dataset.confirmed = '1';
      const orig = btn.textContent;
      btn.textContent = _mgrUiFmt('task.clear_confirm', 'Удалить {count}?', {count: done.length});
      setTimeout(() => { btn.textContent = orig; delete btn.dataset.confirmed; }, 3000);
      return;
    }
    try {
      for (const t of done) {
        await fetch('/api/tasks/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id:t.id})});
      }
      this.load();
      showToast(_mgrUiFmt('task.deleted_count', 'Удалено {count} задач', {count: done.length}), 'success');
    } catch(e) { showToast(_mgrUiError(e), 'error'); }
  },
  _modal(title, vals, onSave, showStatus=false) {
    const m = document.createElement('div');
    m.className = 'mgr-modal';
    m.innerHTML = `<div class="modal-body">
      <h3>${esc(title)}</h3>
      <label>${esc(_mgrCommonText('title_label', 'Название'))}</label><input id="_mt" value="${esc(vals.title)}">
      <label>${esc(_mgrCommonText('description_label', 'Описание'))}</label><textarea id="_md" rows="3">${esc(vals.description)}</textarea>
      <label>${esc(_mgrCommonText('priority_label', 'Приоритет'))}</label><select id="_mp">${_mgrPriorityOptions(vals.priority)}</select>
      ${showStatus ? `<label>${esc(_mgrCommonText('status_label', 'Статус'))}</label><select id="_ms">${_mgrStatusOptions('task_edit_statuses', vals.status, ['pending', 'done', 'failed'], 'code')}</select>` : ''}
      <div class="modal-actions">
        <button class="btn btn-default" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn btn-primary" id="_msave">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
      </div>
    </div>`;
    document.body.appendChild(m);
    m.querySelector('#_msave').onclick = () => {
      const r = {title:m.querySelector('#_mt').value, description:m.querySelector('#_md').value, priority:m.querySelector('#_mp').value};
      if (showStatus) r.status = m.querySelector('#_ms').value;
      m.remove();
      onSave(r);
    };
    m.addEventListener('click', (e) => { if (e.target === m) m.remove(); });
    m.querySelector('#_mt').focus();
  }
};

// ═══════════════════════════════════════════════════
//  Review Manager (Koan review queue)
// ═══════════════════════════════════════════════════
const reviewMgr = {
  items: [],
  status: {},
  async load() {
    const list = document.getElementById('reviewMgrList');
    if (list && !this.items.length) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>`;
    }
    try {
      const r = await fetch('/api/reviews');
      const d = await r.json();
      const allItems = d.reviews || [];
      this.status = d.status || {};
      // Client-side filter
      const filter = document.getElementById('reviewFilterStatus')?.value || '';
      this.items = filter ? allItems.filter(i => (i.data||{}).status === filter) : allItems;
      this.render();
    } catch(e) { console.error('reviewMgr.load', e); }
  },
  render() {
    const list = document.getElementById('reviewMgrList');
    if (!this.items.length) {
      const st = this.status;
      const info = st.reviews_pending ? _mgrUiFmt('review.pending_info', 'Pending: {pending}, Paused: {paused}', {
        pending: st.reviews_pending,
        paused: st.reviews_paused || 0,
      }) : '';
      list.innerHTML = `<div class="mgr-empty">${esc(_mgrUiText('review.empty', 'Нет ревью'))}${info ? `<br><small>${esc(info)}</small>` : ''}</div>`;
      return;
    }
    list.innerHTML = this.items.map(item => {
      const d = item.data || {};
      const typeKey = d.review_type === 'reflection_review' ? 'reflection_review' : d.review_type === 'task_review' ? 'task_review' : 'default';
      const typeLabel = _mgrReviewTypeLabel(typeKey);
      const statusBadge = d.status || 'pending';
      const resultBadge = d.result ? `<span class="chip-status mgr-chip ${_mgrChipKind(d.result)}">${esc(d.result)}</span>` : '';
      const verdict = d.verdict ? `<div class="mgr-review-verdict">${esc(d.verdict.substring(0,200))}</div>` : '';
      const question = d.user_question
        ? `<div class="mgr-review-question">${esc(_mgrUiText('review.question_prefix', 'Вопрос:'))} ${esc(d.user_question.substring(0,120))}</div>`
        : '';
      return `<div class="mgr-row mgr-review-row">
        <span class="mgr-id">#${item.id}</span>
        <span class="chip-status mgr-chip ${_mgrChipKind(d.review_type||'')}">${esc(typeLabel)}</span>
        <span class="mgr-title">${esc((item.title||'').substring(0,60))}</span>
        <span class="chip-status mgr-chip ${_mgrChipKind(statusBadge)}">${esc(statusBadge)}</span>
        ${resultBadge}
        ${verdict}
        ${question}
      </div>`;
    }).join('');
  }
};

// ═══════════════════════════════════════════════════
//  User Requests Manager (user queue)
// ═══════════════════════════════════════════════════
const userReqMgr = {
  items: [],
  pendingCount: 0,
  expandedId: null,
  async load() {
    const list = document.getElementById('userReqMgrList');
    if (list && !this.items.length) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>`;
    }
    try {
      const r = await fetch('/api/user-requests');
      const d = await r.json();
      this.items = d.requests || [];
      this.pendingCount = d.pending_count || 0;
      this.render();
      this.updateBadge();
    } catch(e) { console.error('userReqMgr.load', e); }
  },
  _deliverySummaryText(result) {
    if (!result || typeof result !== 'object') return '';
    const parts = [];
    const diagnostics = result.diagnostics && typeof result.diagnostics === 'object' ? result.diagnostics : {};
    const nextAction = result.next_action || diagnostics.next_action || {};
    if (result.status) parts.push(String(result.status));
    if (result.channel) parts.push(String(result.channel));
    if (result.target_ref) parts.push(String(result.target_ref));
    if (result.message_id) parts.push(`msg ${result.message_id}`);
    if (result.sender) parts.push(`sender ${result.sender}`);
    if (result.verified_at) parts.push(`verified ${result.verified_at}`);
    if (result.failure_reason || diagnostics.mapped_reason) parts.push(`reason ${result.failure_reason || diagnostics.mapped_reason}`);
    if (nextAction && nextAction.label) parts.push(`next ${nextAction.label}`);
    if (result.error) parts.push(`error ${result.error}`);
    return parts.join(' · ');
  },
  _renderDeliveryResult(result) {
    const summary = this._deliverySummaryText(result);
    if (!summary) return '';
    const diagnostics = result && result.diagnostics && typeof result.diagnostics === 'object' ? result.diagnostics : {};
    const nextAction = result.next_action || diagnostics.next_action || {};
    const details = [];
    if (result.route_explanation) details.push(`route: ${result.route_explanation}`);
    if (diagnostics.mapped_reason || result.failure_reason) details.push(`mapped: ${diagnostics.mapped_reason || result.failure_reason}`);
    if (nextAction && nextAction.label) details.push(`next: ${nextAction.label}`);
    if (diagnostics.raw_error) details.push(`raw: ${diagnostics.raw_error}`);
    if (diagnostics.circuit && diagnostics.circuit.open) {
      details.push(`circuit: open until ${diagnostics.circuit.open_until || '?'}`);
    }
    const detailHtml = details.length
      ? `<div class="ureq-text ureq-context">${esc(details.join('\n'))}</div>`
      : '';
    return `<div class="ureq-section"><div class="ureq-label">Delivery</div><div class="ureq-text ureq-context">${esc(summary)}</div>${detailHtml}</div>`;
  },
  _renderMvpSendAction(data) {
    const action = data.approval_action || {};
    if (!action || action.type !== 'channel_send') return '';
    const display = data.approval_display || {};
    const routeInfo = data.route || {};
    const sender = data.sender_account || {};
    const risk = data.risk || {};
    const attachments = Array.isArray(data.attachments) ? data.attachments : (Array.isArray(action.attachments) ? action.attachments : []);
    const route = display.route_label || routeInfo.label || [action.channel, action.channel_id].filter(Boolean).join(':');
    const attachmentText = attachments.length
      ? attachments.map((item, index) => {
          const name = item && (item.name || item.path || item.url || item.type) ? (item.name || item.path || item.url || item.type) : `attachment ${index + 1}`;
          const type = item && item.type ? ` (${item.type})` : '';
          return `${name}${type}`;
        }).join(', ')
      : '';
    const riskText = risk.level
      ? `${risk.level}${Array.isArray(risk.reasons) && risk.reasons.length ? `: ${risk.reasons.join(', ')}` : ''}`
      : '';
    const lines = [
      `target: ${display.target_label || route || 'channel_send'}`,
      sender.display_label ? `sender: ${sender.display_label}` : '',
      display.redacted_identifier ? `identifier: ${display.redacted_identifier}` : '',
      display.person_state ? `person: ${display.person_state}` : '',
      `route: ${route || 'channel_send'}`,
      riskText ? `risk: ${riskText}` : '',
      `status: ${data.approval_status || data.status || 'pending'}`,
      data.target_refreshed_at ? `target refreshed: ${data.target_refreshed_at}` : '',
      `idempotency: ${data.idempotency_key || action.idempotency_key || ''}`,
      attachmentText ? `attachments: ${attachmentText}` : 'attachments: none',
      `text: ${action.text || ''}`,
    ].filter((line) => !line.endsWith(': '));
    return `<div class="ureq-section"><div class="ureq-label">Send draft</div><div class="ureq-text ureq-context">${esc(lines.join('\n'))}</div></div>`;
  },
  render() {
    const list = document.getElementById('userReqMgrList');
    if (!this.items.length) {
      list.innerHTML = `<div class="mgr-empty">${esc(_mgrUserReqMessage('empty_state', 'Нет запросов к пользователю'))}</div>`;
      return;
    }
    list.innerHTML = this.items.map(item => {
      const d = item.data || item;
      const isPending = d.status === 'pending';
      const isExpanded = this.expandedId === item.id;
      const sourceCfg = _mgrUserReqSource(d.source_type);
      // The source is identified by its label, not a decorative glyph.
      const sourceLabel = sourceCfg.label || 'Задача';
      const statusCfg = _mgrUserReqStatus(d.status);
      const statusBadge = statusCfg.badge_class || (isPending ? 'pending' : 'answered');
      const statusText = statusCfg.label || (isPending ? 'ожидает' : 'отвечен');
      const cardClass = statusCfg.card_class || (isPending ? 'ureq-pending' : 'ureq-answered');
      const questionText = d.question || item.title || '';
      const created = item.created ? new Date(item.created).toLocaleString('ru') : '';
      const createdIcon = 'Создано:';
      const conflict = d.person_conflict || {};
      const isPersonConflict = d.type === 'person_conflict' && conflict && typeof conflict === 'object';
      const isMvpSendApproval = d.source_type === 'mvp_runtime'
        && d.approval_action
        && d.approval_action.type === 'channel_send';
      const isInboundFollowup = d.draft_origin === 'inbound_followup'
        && d.inbound_followup
        && typeof d.inbound_followup === 'object';
      const sendClaimHeld = isMvpSendApproval && this._sendClaimHeld(d);

      // Collapsed header
      let html = `<div class="ureq-card ${cardClass}${isExpanded ? ' ureq-expanded' : ''}" data-id="${item.id}">`;
      html += `<div class="ureq-header" role="button" tabindex="0" aria-expanded="${isExpanded}" onclick="userReqMgr.toggle(${item.id})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();this.click()}">`;
      html += `<span class="ureq-id">#${item.id}</span>`;
      html += `<span class="chip-status mgr-chip ${_mgrChipKind(d.source_type||'')}">${esc(_mgrLabel(sourceLabel))}</span>`;
      html += `<span class="ureq-question">${esc(questionText)}</span>`;
      html += `<span class="chip-status mgr-chip ${_mgrChipKind(statusBadge)}">${esc(statusText)}</span>`;
      html += `<span class="ureq-chevron">${isExpanded ? _mgrControlIcon('expand_expanded', '▾') : _mgrControlIcon('expand_collapsed', '▸')}</span>`;
      html += `</div>`;

      // Expanded body
      if (isExpanded) {
        html += `<div class="ureq-body">`;
        // Source info
        html += `<div class="ureq-meta">`;
        html += `<span>${esc(_mgrLabel(sourceLabel))} #${d.source_id || '?'}</span>`;
        if (created) html += `<span>${esc(createdIcon)} ${created}</span>`;
        html += `</div>`;
        // Full question
        html += `<div class="ureq-section"><div class="ureq-label">${esc(_mgrUserReqLabel('question_from_koan', 'Вопрос от Koan:'))}</div>`;
        html += `<div class="ureq-text">${esc(questionText)}</div></div>`;
        // Context
        if (d.context) {
          html += `<div class="ureq-section"><div class="ureq-label">${esc(_mgrUserReqLabel('context', 'Контекст:'))}</div>`;
          html += `<div class="ureq-text ureq-context">${esc(d.context)}</div></div>`;
        }
        if (isMvpSendApproval) {
          html += this._renderMvpSendAction(d);
          html += this._renderDeliveryResult(d.delivery_result);
          if (isInboundFollowup) {
            const inbound = d.inbound_followup || {};
            const classification = inbound.classification || {};
            const label = classification.kind || 'candidate';
            const snippet = inbound.snippet || '';
            html += `<div class="ureq-section"><div class="ureq-label">${esc(_mgrUserReqLabel('inbound_followup', 'Входящий ответ:'))}</div>`;
            html += `<div class="ureq-text ureq-context">${esc(label)}${snippet ? ': ' + esc(snippet) : ''}</div></div>`;
          }
        }
        if (isPersonConflict) {
          html += this._renderPersonConflict(item, d, conflict);
        }
        // Response or input
        if (d.response) {
          html += `<div class="ureq-section"><div class="ureq-label">${esc(_mgrUserReqLabel('response', 'Ваш ответ:'))}</div>`;
          html += `<div class="ureq-text ureq-response">${esc(d.response)}</div></div>`;
        } else if (isPending && sendClaimHeld) {
          // I17: пока сообщение отправляется, решать нечего — ни правки, ни отказа.
          html += `<div class="ureq-section"><div class="ureq-text">${esc(_mgrUserReqMessage('send_in_flight', 'Сообщение отправляется, дождитесь результата.'))}</div>`;
          html += `<div class="ureq-actions">`;
          html += `<button class="btn btn-default ureq-btn" onclick="event.stopPropagation();userReqMgr.openMvpDraftChannel(${item.id})">${esc(_mgrUserReqDecisionLabel('open_channel', 'Открыть канал'))}</button>`;
          html += `</div></div>`;
        } else if (isPending) {
          html += `<div class="ureq-section"><div class="ureq-label">${esc(_mgrUserReqLabel('response_input', 'Ваш ответ:'))}</div>`;
          html += `<textarea class="ureq-input" id="ureqInput${item.id}" placeholder="${esc(_mgrUserReqMessage('input_placeholder', 'Напишите ответ для Koan...'))}" rows="3"></textarea>`;
          html += `<div class="ureq-actions">`;
          if (isPersonConflict) {
            html += `<button class="btn btn-primary ureq-btn ureq-btn-send" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'same')">${esc(_mgrUserReqDecisionLabel('same', 'Это один человек'))}</button>`;
            html += `<button class="btn btn-primary ureq-btn ureq-btn-send" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'different')">${esc(_mgrUserReqDecisionLabel('different', 'Это разные'))}</button>`;
            html += `<button class="btn btn-ghost ureq-btn ureq-btn-skip" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'unknown')">${esc(_mgrUserReqDecisionLabel('unknown', 'Пометь как неизвестно'))}</button>`;
          } else if (isMvpSendApproval) {
            html += `<button class="btn btn-primary ureq-btn ureq-btn-send" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'approve')">${esc(_mgrUserReqDecisionLabel('approve', isInboundFollowup ? 'Подтвердить ответ' : 'Подтвердить'))}</button>`;
            html += `<button class="btn btn-default ureq-btn" onclick="event.stopPropagation();userReqMgr.editMvpDraft(${item.id})">${esc(_mgrUserReqDecisionLabel('edit_draft', 'Изменить'))}</button>`;
            if (isInboundFollowup) {
              html += `<button class="btn btn-default ureq-btn" onclick="event.stopPropagation();userReqMgr.convertInboundCandidateToTask(${item.id})">${esc(_mgrUserReqDecisionLabel('convert_to_task', 'В задачу'))}</button>`;
              html += `<button class="btn btn-ghost ureq-btn ureq-btn-skip" onclick="event.stopPropagation();userReqMgr.ignoreInboundThread(${item.id})">${esc(_mgrUserReqDecisionLabel('ignore_thread', 'Игнорировать тред'))}</button>`;
            } else {
              html += `<button class="btn btn-default ureq-btn" onclick="event.stopPropagation();userReqMgr.refreshMvpDraftTarget(${item.id})">${esc(_mgrUserReqDecisionLabel('refresh_target', 'Обновить цель'))}</button>`;
            }
            html += `<button class="btn btn-default ureq-btn" onclick="event.stopPropagation();userReqMgr.openMvpDraftChannel(${item.id})">${esc(_mgrUserReqDecisionLabel('open_channel', 'Открыть канал'))}</button>`;
            html += `<button class="btn btn-ghost ureq-btn ureq-btn-skip" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'reject')">${esc(_mgrUserReqDecisionLabel('reject', 'Отклонить'))}</button>`;
          } else {
            html += `<button class="btn btn-ghost ureq-btn ureq-btn-skip" onclick="event.stopPropagation();userReqMgr.answer(${item.id},'skip')">${esc(_mgrUserReqAction('skip', '⏭ Пропустить'))}</button>`;
            html += `<button class="btn btn-primary ureq-btn ureq-btn-send" onclick="event.stopPropagation();userReqMgr.answer(${item.id})">${esc(_mgrUserReqAction('send', 'Отправить'))}</button>`;
          }
          html += `</div></div>`;
        }
        html += `</div>`;
      }
      html += `</div>`;
      return html;
    }).join('');
    // Auto-focus textarea if expanded
    if (this.expandedId) {
      const ta = document.getElementById('ureqInput' + this.expandedId);
      if (ta) ta.focus();
    }
  },
  toggle(id) {
    this.expandedId = this.expandedId === id ? null : id;
    this.render();
  },
  // Захват отправки держится (сервер отказывает правке, отказу и второму
  // «Принять»). Захват старше срока — сбой посреди отправки: решения видны,
  // «Подтвердить» сверит канал. Срок — _MVP_SEND_CLAIM_TTL_SECONDS сервера.
  _SEND_CLAIM_TTL_SECONDS: 10 * 60,
  _sendClaimHeld(data) {
    if (String(data?.approval_status || '').trim() !== 'sending') return false;
    const started = Number(data?.sending_started_at || 0);
    if (!Number.isFinite(started) || started <= 0) return true;
    return Date.now() / 1000 - started < this._SEND_CLAIM_TTL_SECONDS;
  },
  _itemById(id) {
    return this.items.find((item) => Number(item.id || 0) === Number(id || 0));
  },
  _mvpDraftChannelRef(data) {
    const action = data?.approval_action || {};
    const target = action.target || {};
    return String(target.ref || [action.channel, action.channel_id].filter(Boolean).join(':') || '').trim();
  },
  async _draftAction(id, payload, successMessage) {
    const card = document.querySelector(`.ureq-card[data-id="${id}"]`);
    const btns = card ? card.querySelectorAll('.ureq-btn') : [];
    btns.forEach(b => b.classList.add('btn-processing'));
    try {
      const r = await fetch('/api/user-requests/draft-action', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({id, ...payload}),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d.success) throw new Error(d.error || `HTTP ${r.status}`);
      showToast(successMessage, 'success');
      this.expandedId = id;
      this.load();
      if (typeof kernelMgr !== 'undefined') kernelMgr.loadApprovals();
    } catch(e) {
      showToast(_mgrUiError(e.message || e), 'error');
    } finally {
      btns.forEach(b => b.classList.remove('btn-processing'));
    }
  },
  editMvpDraft(id) {
    const ta = document.getElementById('ureqInput' + id);
    const text = ta ? ta.value.trim() : '';
    if (!text) {
      showToast('Введите новый текст черновика', 'warning');
      if (ta) ta.focus();
      return;
    }
    this._draftAction(id, {action: 'edit', text}, 'Черновик обновлён');
  },
  refreshMvpDraftTarget(id) {
    this._draftAction(id, {action: 'refresh_target'}, 'Цель обновлена');
  },
  convertInboundCandidateToTask(id) {
    this._draftAction(id, {action: 'convert_to_task'}, 'Создана задача');
  },
  ignoreInboundThread(id) {
    this._draftAction(id, {action: 'ignore_thread'}, 'Тред проигнорирован');
  },
  async openMvpDraftChannel(id) {
    const item = this._itemById(id);
    const data = item ? (item.data || item || {}) : {};
    const channelRef = this._mvpDraftChannelRef(data);
    if (!channelRef) {
      showToast('У черновика нет канала', 'warning');
      return;
    }
    if (typeof switchTab === 'function') switchTab('channels');
    if (window.channelsMgr && typeof window.channelsMgr.openChannel === 'function') {
      await window.channelsMgr.openChannel(channelRef);
    } else {
      showToast('Панель каналов недоступна', 'warning');
    }
  },
  async answer(id, mode) {
    let response;
    if (mode === 'skip') {
      response = _mgrUserReqMessage('skip_response_value', '[пропущено пользователем]');
    } else {
      const ta = document.getElementById('ureqInput' + id);
      response = ta ? ta.value.trim() : '';
      if (!response) { showToast(_mgrUserReqMessage('empty_response_warning', 'Введите ответ'), 'warning'); if (ta) ta.focus(); return; }
    }
    const card = document.querySelector(`.ureq-card[data-id="${id}"]`);
    const btns = card ? card.querySelectorAll('.ureq-btn-send, .ureq-btn-skip') : [];
    btns.forEach(b => b.classList.add('btn-processing'));
    try {
      const r = await fetch('/api/user-requests/answer', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({id, response})
      });
      const d = await r.json();
      if (d.success) {
        const approvalStatus = d.mvp_approval && d.mvp_approval.approval_status;
        let message = d.resumed
          ? _mgrUserReqMessage('answer_sent_resumed', 'Ответ отправлен, задача возобновлена')
          : _mgrUserReqMessage('answer_sent', 'Ответ отправлен');
        if (approvalStatus === 'sent') message = 'Сообщение отправлено';
        if (approvalStatus === 'rejected') message = 'Отправка отклонена';
        showToast(message, 'success');
        this.expandedId = null;
      } else {
        showToast(d.error || _mgrUserReqMessage('error_fallback', 'Ошибка'), 'error');
      }
      this.load();
    } catch(e) { showToast(_mgrUiError(e.message), 'error'); }
    finally { btns.forEach(b => b.classList.remove('btn-processing')); }
  },
  async answerDecision(id, decision) {
    const ta = document.getElementById('ureqInput' + id);
    const response = ta ? ta.value.trim() : '';
    const card = document.querySelector(`.ureq-card[data-id="${id}"]`);
    const btns = card ? card.querySelectorAll('.ureq-btn') : [];
    btns.forEach(b => b.classList.add('btn-processing'));
    try {
      const r = await fetch('/api/user-requests/answer', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({id, decision, response})
      });
      const d = await r.json();
      if (!r.ok || !d.success) {
        throw new Error(d.error || `HTTP ${r.status}`);
      }
      const approvalStatus = d.mvp_approval && d.mvp_approval.approval_status;
      let message = _mgrUserReqMessage('answer_sent', 'Ответ отправлен');
      if (approvalStatus === 'sent') message = 'Сообщение отправлено';
      if (approvalStatus === 'rejected') message = 'Отправка отклонена';
      showToast(message, 'success');
      this.expandedId = null;
      this.load();
    } catch(e) {
      showToast(_mgrUiError(e.message || e), 'error');
    } finally {
      btns.forEach(b => b.classList.remove('btn-processing'));
    }
  },
  _renderPersonConflict(item, data, conflict) {
    const personIds = Array.isArray(conflict.candidate_person_ids) ? conflict.candidate_person_ids : [];
    const personButtons = personIds.map((id) => {
      const personId = Number(id || 0);
      if (!personId) return '';
      return `<button class="btn btn-default" type="button" onclick="event.stopPropagation();entityMgr.openEntity('person_profile', ${personId})">person#${personId}</button>`;
    }).filter(Boolean).join('');
    const identifierLines = [];
    if (conflict.value_redacted) {
      identifierLines.push(`<div class="ureq-text">${esc(conflict.identifier_type || 'identifier')}: ${esc(conflict.value_redacted)}</div>`);
    }
    for (const group of conflict.groups || []) {
      for (const identifier of group.identifiers || []) {
        identifierLines.push(`<div class="ureq-text">${esc(identifier.identifier_type || 'identifier')}: ${esc(identifier.value_redacted || '')}</div>`);
      }
    }
    const episodeButtons = (conflict.episode_refs || []).map((ref) => {
      const match = String(ref).match(/^episode#(\d+)$/);
      if (!match) return `<span class="chip-status mgr-chip normal">${esc(ref)}</span>`;
      return `<button class="btn btn-default" type="button" onclick="event.stopPropagation();entityMgr.openEntity('episode', ${Number(match[1])})">${esc(ref)}</button>`;
    }).join('');
    const fallbackPersonId = Number(conflict.person_id || data.source_id || 0);
    const fallbackPerson = fallbackPersonId ? `person#${fallbackPersonId}` : _mgrUserReqMessage('no_conflict_candidate', 'Нет person refs');
    return `
      <div class="ureq-section">
        <div class="ureq-label">${esc(_mgrUserReqLabel('candidates', 'Кандидаты:'))}</div>
        <div class="ureq-actions">${personButtons || `<span class="ureq-text">${esc(fallbackPerson)}</span>`}</div>
      </div>
      <div class="ureq-section">
        <div class="ureq-label">${esc(_mgrUserReqLabel('conflicting_identifiers', 'Конфликтующие identifiers:'))}</div>
        ${identifierLines.length ? identifierLines.join('') : `<div class="ureq-text">${esc(_mgrUserReqMessage('no_conflicting_identifiers', 'Нет identifiers'))}</div>`}
      </div>
      <div class="ureq-section">
        <div class="ureq-label">${esc(_mgrUserReqLabel('conflicting_episodes', 'Episodes:'))}</div>
        <div class="ureq-actions">${episodeButtons || `<span class="ureq-text">${esc(_mgrUserReqMessage('no_conflicting_episodes', 'Нет episode refs'))}</span>`}</div>
      </div>
    `;
  },
  updateBadge() {
    const badge = document.getElementById('userReqPendingBadge');
    const btn = document.querySelector('.sidebar-tabs button[data-tab="userrequests"]') || document.getElementById('tabBtnUserReq');
    if (this.pendingCount > 0) {
      badge.hidden = false;
      badge.textContent = this.pendingCount;
      if (typeof setSidebarTabBadge === 'function') {
        setSidebarTabBadge('userrequests', this.pendingCount);
      } else if (btn) {
        btn.textContent = `Запросы: ${this.pendingCount}`;
      }
    } else {
      badge.hidden = true;
      if (typeof setSidebarTabBadge === 'function') {
        setSidebarTabBadge('userrequests', 0);
      } else if (btn) {
        btn.textContent = 'Запросы';
      }
    }
  }
};

// ═══════════════════════════════════════════════════
//  Kernel Capabilities Manager
// ═══════════════════════════════════════════════════
const kernelMgr = {
  approvals: [],
  targetOptions: [],
  targetLoading: false,
  targetLoadPromise: null,
  targetRefreshedAt: 0,
  defaults: {
    read_channel: {targetType: 'channel', targetRef: 'telegram:primary', intent: ''},
    send_message: {targetType: 'channel', targetRef: '', intent: 'hello from Koan kernel'},
    person_status: {targetType: 'person', targetRef: 'unknown', intent: ''},
    check_email: {targetType: 'mailbox', targetRef: 'primary', intent: ''},
  },
  load() {
    this.onCapabilityChange(false);
    this.loadTargets();
    this.loadApprovals();
  },
  _setStatus(label, kind = '') {
    const badge = document.getElementById('kernelStatusBadge');
    if (!badge) return;
    badge.textContent = label;
    badge.className = ['chip-status mgr-chip', _mgrChipKind(kind)].filter(Boolean).join(' ');
  },
  onCapabilityChange(resetIntent = true) {
    const cap = document.getElementById('kernelCapability')?.value || 'read_channel';
    const cfg = this.defaults[cap] || this.defaults.read_channel;
    const targetType = document.getElementById('kernelTargetType');
    const targetRef = document.getElementById('kernelTargetRef');
    const intent = document.getElementById('kernelIntent');
    if (targetType) targetType.value = cfg.targetType;
    if (targetRef && (!targetRef.value || resetIntent)) targetRef.value = cfg.targetRef;
    if (intent) {
      intent.placeholder = cap === 'send_message'
        ? 'Message text to place into an approval request'
        : 'Optional intent summary';
      if (resetIntent) intent.value = cfg.intent;
    }
    this.renderTargetPicker();
    if (cfg.targetType === 'channel' && !this.targetOptions.length && !this.targetLoading) this.loadTargets();
  },
  async loadTargets(force = false) {
    if (this.targetLoadPromise && !force) return this.targetLoadPromise;
    this.targetLoading = true;
    this.renderTargetPicker();
    this.targetLoadPromise = (async () => {
      const rootResp = await fetch('/api/channels');
      const rootData = await rootResp.json().catch(() => ({}));
      if (!rootResp.ok || rootData.success === false) throw new Error(rootData.error || `HTTP ${rootResp.status}`);
      const roots = Array.isArray(rootData.channels) ? rootData.channels : [];
      const options = [];
      const seen = new Set();
      const addOption = (option) => {
        const value = String(option.value || '').trim();
        if (!value || seen.has(value)) return;
        seen.add(value);
        options.push({...option, value});
      };
      for (const root of roots) {
        const rootKey = String(root.channel_key || '').trim();
        if (!rootKey) continue;
        const rootLabel = this._rootTargetLabel(root);
        const accountIdentity = root.account_identity || {
          channel_key: rootKey,
          display_label: root.title || rootKey,
          root_label: root.title || rootKey,
        };
        addOption({
          value: rootKey,
          label: rootLabel,
          rootKey,
          rootLabel,
          accountIdentity,
          canSend: false,
          kind: 'channel',
          unread: Number(root.unread || 0),
          pinned: Boolean(root.pinned),
          lastMessageAt: Number(root.last_message_at || 0),
          refreshedAt: Number(root.subchannels_synced_at || 0),
          health: {status: 'readonly', reason: 'root target is read-only for send_message'},
        });
        if (!rootKey.startsWith('telegram:') || Number(root.subchannel_count || 0) <= 0) continue;
        try {
          const refreshParam = force ? '&refresh=1' : '';
          const subResp = await fetch(`/api/channels/${encodeURIComponent(rootKey)}/subchannels?limit=80${refreshParam}`);
          const subData = await subResp.json().catch(() => ({}));
          if (!subResp.ok || subData.success === false) continue;
          for (const sub of subData.subchannels || []) {
            const key = String(sub.channel_key || '').trim();
            const caps = sub.capabilities || {};
            const kind = String(sub.kind || '').trim();
            const targetIdentity = sub.target_identity || {};
            const personState = String(targetIdentity.person_state || '').trim();
            const health = sub.health || {};
            const healthStatus = String(health.status || '').trim() || (sub.stale ? 'stale' : 'unknown');
            const refreshRequired = Boolean(sub.stale) && !force;
            const canSend = !refreshRequired
              && healthStatus !== 'auth_required'
              && healthStatus !== 'blocked'
              && healthStatus !== 'readonly'
              && kind !== 'folder'
              && personState !== 'ambiguous'
              && caps.can_send !== false
              && caps.can_send !== undefined;
            const identityLabel = String(targetIdentity.display_label || sub.title || key).trim();
            const normalizedLabel = String(sub.normalized_label || `${rootLabel} / ${identityLabel}`).trim();
            addOption({
              value: key,
              label: normalizedLabel,
              rootKey,
              rootLabel,
              accountIdentity: sub.account_identity || accountIdentity,
              canSend,
              kind,
              targetIdentity,
              health,
              stale: Boolean(sub.stale),
              refreshRequired,
              readonly: Boolean(sub.is_readonly),
              unread: Number(sub.unread || 0),
              pinned: Boolean(sub.pinned),
              lastMessageAt: Number(sub.last_message_at || 0),
              refreshedAt: Number(sub.refreshed_at || health.refreshed_at || root.subchannels_synced_at || 0),
            });
          }
        } catch (_) {
          // Keep the root target list usable even if a subchannel refresh fails.
        }
      }
      options.sort((a, b) => {
        if (a.canSend !== b.canSend) return a.canSend ? -1 : 1;
        return String(a.label || '').localeCompare(String(b.label || ''), 'ru');
      });
      this.targetOptions = options;
      this.targetRefreshedAt = Date.now();
    })().catch((e) => {
      showToast(_mgrUiError(e.message || e), 'error');
    }).finally(() => {
      this.targetLoading = false;
      this.targetLoadPromise = null;
      this.renderTargetPicker();
    });
    return this.targetLoadPromise;
  },
  refreshTargets() {
    this.loadTargets(true);
  },
  _targetOptionsForCapability(capability) {
    const query = (document.getElementById('kernelTargetSearch')?.value || '').trim().toLowerCase();
    let options = [];
    if (capability === 'send_message') options = this.targetOptions.filter((target) => target.canSend);
    else if (capability === 'read_channel') options = this.targetOptions;
    if (!query) return options;
    return options.filter((target) => this._targetMatchesSearch(target, query));
  },
  _rootTargetLabel(root) {
    const rootKey = String(root.channel_key || '').trim();
    const normalized = String(root.normalized_label || '').trim();
    if (normalized) return normalized;
    const title = String(root.title || '').trim();
    if (rootKey.startsWith('telegram:')) {
      const account = rootKey.split(':')[1] || 'primary';
      return `Telegram / ${account}`;
    }
    return title || rootKey;
  },
  _targetMatchesSearch(target, query) {
    const identity = target.targetIdentity || {};
    const health = target.health || {};
    const account = target.accountIdentity || {};
    const haystack = [
      target.value,
      target.label,
      target.rootLabel,
      target.kind,
      health.status,
      health.reason,
      identity.display_label,
      identity.person_state,
      identity.redacted_identifier,
      account.display_label,
    ].map((value) => String(value || '').toLowerCase()).join(' ');
    return haystack.includes(query);
  },
  renderTargetPicker() {
    const cap = document.getElementById('kernelCapability')?.value || 'read_channel';
    const field = document.getElementById('kernelTargetPickerField');
    const picker = document.getElementById('kernelTargetPicker');
    const targetRef = document.getElementById('kernelTargetRef');
    const note = document.getElementById('kernelTargetNote');
    if (!field || !picker) return;
    const usesChannel = cap === 'read_channel' || cap === 'send_message';
    field.style.display = usesChannel ? 'flex' : 'none';
    if (!usesChannel) return;
    const options = this._targetOptionsForCapability(cap);
    const current = (targetRef?.value || '').trim();
    const emptyLabel = this.targetLoading
      ? 'Loading targets...'
      : cap === 'send_message'
        ? 'Choose a sendable target'
        : 'Choose a target';
    let html = `<option value="">${esc(emptyLabel)}</option>`;
    const groups = new Map();
    for (const target of options) {
      const groupLabel = `${target.rootLabel || 'Other'} / ${target.canSend ? 'sendable' : 'read-only'}`;
      if (!groups.has(groupLabel)) groups.set(groupLabel, []);
      groups.get(groupLabel).push(target);
    }
    for (const [groupLabel, targets] of groups.entries()) {
      html += `<optgroup label="${esc(groupLabel)}">`;
      html += targets.map((target) => {
        const suffix = this._targetOptionSuffix(target);
        return `<option value="${esc(target.value)}">${esc(target.label || target.value)}${esc(suffix)}</option>`;
      }).join('');
      html += '</optgroup>';
    }
    picker.innerHTML = html;
    if (current && options.some((target) => target.value === current)) {
      picker.value = current;
    } else if (!current && options.length && targetRef) {
      picker.value = options[0].value;
      targetRef.value = options[0].value;
    } else {
      picker.value = '';
    }
    if (note) {
      const selectedValue = (targetRef?.value || picker.value || '').trim();
      const selected = this.targetOptions.find((target) => target.value === selectedValue);
      note.textContent = this._targetPickerNote(selected, options.length);
    }
  },
  _targetOptionSuffix(target) {
    const parts = [];
    const identity = target.targetIdentity || {};
    const health = target.health || {};
    const account = target.accountIdentity || {};
    if (target.kind) parts.push(String(target.kind).replace(/_/g, ' '));
    const state = String(identity.person_state || '').trim();
    if (state === 'known_person') parts.push('known person');
    else if (state === 'candidate_person') parts.push('candidate');
    else if (state === 'ambiguous') parts.push('ambiguous');
    else if (state === 'unknown') parts.push('identity unknown');
    else if (state === 'not_person') parts.push('group/channel');
    else if (state) parts.push(state.replace(/_/g, ' '));
    if (identity.conversation_blacklisted) parts.push('privacy restricted');
    if (target.pinned) parts.push('pinned');
    if (target.unread) parts.push(`${target.unread} unread`);
    if (target.readonly) parts.push('read-only');
    if (health.status) parts.push(String(health.status).replace(/_/g, ' '));
    if (target.stale) parts.push('stale');
    if (target.refreshRequired) parts.push('refresh required');
    if (target.lastMessageAt) parts.push(`last ${this._formatShortDate(target.lastMessageAt)}`);
    if (account.display_label) parts.push(`from ${account.display_label}`);
    if (target.canSend) parts.push('can send');
    return parts.length ? ` · ${parts.join(' · ')}` : '';
  },
  _targetPickerNote(target, visibleCount) {
    const parts = [];
    parts.push(`${visibleCount} visible target${visibleCount === 1 ? '' : 's'}`);
    if (this.targetRefreshedAt) parts.push(`loaded ${new Date(this.targetRefreshedAt).toLocaleTimeString()}`);
    if (!target) return parts.join(' · ');
    const health = target.health || {};
    const account = target.accountIdentity || {};
    if (target.kind) parts.push(`kind ${String(target.kind).replace(/_/g, ' ')}`);
    if (health.status) parts.push(`health ${String(health.status).replace(/_/g, ' ')}`);
    if (target.refreshRequired) parts.push('refresh before sending');
    if (target.unread) parts.push(`${target.unread} unread`);
    if (target.lastMessageAt) parts.push(`last activity ${this._formatShortDate(target.lastMessageAt)}`);
    if (account.display_label) parts.push(`account ${account.display_label}`);
    return parts.join(' · ');
  },
  _formatShortDate(value) {
    const ts = Number(value || 0);
    if (!ts) return '';
    const ms = ts < 1000000000000 ? ts * 1000 : ts;
    return new Date(ms).toLocaleString();
  },
  applyTargetPicker() {
    const picker = document.getElementById('kernelTargetPicker');
    const targetRef = document.getElementById('kernelTargetRef');
    if (picker && targetRef && picker.value) targetRef.value = picker.value;
  },
  _payload() {
    const capability = document.getElementById('kernelCapability')?.value || 'read_channel';
    const rawIntent = (document.getElementById('kernelIntent')?.value || '').trim();
    const intentSummary = capability === 'send_message' && rawIntent && !/(^|\s)(text=|message=)/.test(rawIntent)
      ? `text=${rawIntent}`
      : rawIntent;
    return {
      command: capability,
      target_type: document.getElementById('kernelTargetType')?.value || 'channel',
      target_ref: (document.getElementById('kernelTargetRef')?.value || '').trim(),
      intent_summary: intentSummary,
    };
  },
  async run() {
    const payload = this._payload();
    if ((payload.command === 'send_message' || payload.command === 'read_channel') && !payload.target_ref) {
      showToast('Выберите канал или чат', 'warning');
      this.renderTargetPicker();
      return;
    }
    const answer = document.getElementById('kernelAnswer');
    const packet = document.getElementById('kernelPacket');
    if (answer) answer.textContent = 'Running...';
    if (packet) packet.textContent = '';
    this._setStatus('running', 'in_progress');
    try {
      const r = await fetch('/api/command', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d.ok) throw new Error(d.error || `HTTP ${r.status}`);
      const result = d.result || {};
      if (answer) answer.textContent = result.answer || 'No answer returned.';
      if (packet) packet.textContent = JSON.stringify(result.packet || result, null, 2);
      this._setStatus('done', 'done');
      if (payload.command === 'send_message') {
        await this.loadApprovals();
        if (typeof userReqMgr !== 'undefined') userReqMgr.load();
      }
    } catch (e) {
      if (answer) answer.textContent = `Error: ${e.message || e}`;
      this._setStatus('error', 'failed');
      showToast(_mgrUiError(e.message || e), 'error');
    }
  },
  async loadApprovals() {
    const list = document.getElementById('kernelApprovalList');
    if (list && !this.approvals.length) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>`;
    }
    try {
      const r = await fetch('/api/user-requests');
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
      const requests = Array.isArray(d.requests) ? d.requests : [];
      this.approvals = requests.filter((item) => {
        const data = item.data || item || {};
        const action = data.approval_action || {};
        return data.source_type === 'mvp_runtime'
          && action
          && action.type === 'channel_send';
      });
      this.renderApprovals();
    } catch (e) {
      if (list) list.innerHTML = `<div class="mgr-empty">${esc(_mgrUiError(e.message || e))}</div>`;
    }
  },
  renderApprovals() {
    const list = document.getElementById('kernelApprovalList');
    const badge = document.getElementById('kernelApprovalCount');
    const pendingCount = this.approvals.filter((item) => {
      const data = item.data || item || {};
      return data.status === 'pending' || data.approval_status === 'pending';
    }).length;
    if (badge) {
      badge.hidden = !pendingCount;
      badge.textContent = String(pendingCount);
    }
    if (!list) return;
    if (!this.approvals.length) {
      list.innerHTML = '<div class="mgr-empty">No kernel approvals yet</div>';
      return;
    }
    list.innerHTML = this.approvals.slice(0, 8).map((item) => {
      const data = item.data || item || {};
      const question = data.question || item.title || 'Approval request';
      const sourceId = data.source_id || 'mvp_runtime';
      const delivery = userReqMgr._deliverySummaryText(data.delivery_result);
      const approvalStatus = data.approval_status || data.status || '';
      const created = item.created ? new Date(item.created).toLocaleString('ru') : '';
      return `<div class="mgr-row kernel-approval-row">
        <span class="mgr-id">#${esc(String(item.id || '?'))}</span>
        <div class="kernel-approval-main">
          <div class="kernel-approval-question">${esc(String(question))}</div>
          <div class="kernel-approval-meta">${esc(String(sourceId))}${approvalStatus ? ` · ${esc(String(approvalStatus))}` : ''}${delivery ? ` · ${esc(delivery)}` : ''}${created ? ` · ${esc(created)}` : ''}</div>
        </div>
        <button class="btn btn-default" type="button" onclick="kernelMgr.openApproval(${Number(item.id || 0)})">Open</button>
      </div>`;
    }).join('');
  },
  openApproval(id) {
    if (!id) return;
    if (typeof userReqMgr !== 'undefined') {
      userReqMgr.expandedId = id;
    }
    switchTab('userrequests');
  },
};

// ═══════════════════════════════════════════════════
//  Entity Manager
// ═══════════════════════════════════════════════════
const entityMgr = {
  types: [],
  currentType: null,
  entries: [],
  // Pagination state
  page: 1,
  pageSize: 30,
  total: 0,
  filtered: 0,
  // Sort/filter state
  sortBy: 'id',
  sortOrder: 'desc',
  filterField: '',
  filterValue: '',
  searchQuery: '',
  _searchTimeout: null,
  _detailRequest: 0,
  _personReturnWorkspace: 'chat',
  _personReturnFocus: null,

  async loadTypes() {
    const list = document.getElementById('entityMgrList');
    if (list && !this.types.length) {
      list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>`;
    }
    try {
      const r = await fetch('/api/entities/types');
      const d = await r.json();
      this.types = d.types || [];
      const sel = document.getElementById('entityTypeSelect');
      const cur = sel.value;
      sel.innerHTML = `<option value="">${esc(_mgrUiText('entity.type_placeholder', '— Тип сущности —'))}</option>` +
        this.types.map(t => {
          const cnt = t.entries_count != null ? ` (${t.entries_count})` : '';
          const bi = t.builtin ? _mgrUiText('entity.builtin_badge', ' [builtin]') : '';
          return `<option value="${t.type}">${esc(t.icon || '')} ${esc(t.title||t.type)}${cnt}${bi}</option>`;
        }).join('');
      if (cur) { sel.value = cur; this.selectType(cur); }
    } catch(e) { console.error('entityMgr.loadTypes', e); }
  },
  async selectType(typeId) {
    this.currentType = typeId;
    this.page = 1;
    this.searchQuery = '';
    this.filterField = '';
    this.filterValue = '';
    const sub = document.getElementById('entitySubToolbar');
    const list = document.getElementById('entityMgrList');
    if (!typeId) { sub.hidden = true; list.innerHTML = ''; return; }
    sub.hidden = false;
    // Update search input
    const si = document.getElementById('entitySearchInput');
    if (si) si.value = '';
    this.loadEntries();
  },
  async loadEntries() {
    const list = document.getElementById('entityMgrList');
    if (!this.currentType) return;
    list.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>`;
    try {
      const params = new URLSearchParams();
      params.set('limit', this.pageSize);
      params.set('offset', (this.page - 1) * this.pageSize);
      if (this.sortBy) params.set('sort', this.sortBy);
      if (this.sortOrder) params.set('order', this.sortOrder);
      if (this.searchQuery) params.set('q', this.searchQuery);
      if (this.filterField && this.filterValue) {
        params.set('filter_field', this.filterField);
        params.set('filter_value', this.filterValue);
      }
      const r = await fetch(`/api/entities/${encodeURIComponent(this.currentType)}?${params}`);
      const d = await r.json();
      this.entries = d.entries || [];
      this.total = d.total || this.entries.length;
      this.filtered = d.filtered != null ? d.filtered : this.total;
      this.render();
    } catch(e) { list.innerHTML = `<div class="mgr-empty">${esc(_mgrUiText('entity.load_error', 'Ошибка загрузки'))}</div>`; }
  },
  render() {
    const list = document.getElementById('entityMgrList');
    if (!this.entries.length) {
      const filteredHint = this.searchQuery || this.filterValue
        ? _mgrUiText('entity.filtered_hint', ' (попробуйте изменить фильтр)')
        : '';
      list.innerHTML = `<div class="mgr-empty">${esc(_mgrUiText('entity.empty', 'Нет записей'))}${esc(filteredHint)}</div>`;
      this._renderPagination();
      return;
    }
    list.innerHTML = this.entries.map(e => {
      let extra = '';
      // Category/status badges from metadata
      if (e.category) extra += `<span class="chip-status mgr-chip entity-cat">${esc(e.category)}</span>`;
      if (e.quality === 'important') extra += `<span class="chip-status mgr-chip important">Важно</span>`;
      if (e.status) extra += `<span class="chip-status mgr-chip ${_mgrChipKind(e.status)}">${esc(_mgrStatusText(e.status, 'code'))}</span>`;
      if (e.review_type) {
        const typeIcon = _mgrReviewTypeLabel(e.review_type);
        if (typeIcon) extra += `<span class="chip-status mgr-chip ${_mgrChipKind(e.review_type)}">${esc(typeIcon)}</span>`;
      }
      if (e.result) extra += `<span class="chip-status mgr-chip ${_mgrChipKind(e.result)}">${esc(e.result)}</span>`;
      if (e.priority && e.priority !== 'normal') extra += `<span class="chip-status mgr-chip ${_mgrChipKind(e.priority)}">${esc(_mgrPriorityText(e.priority, 'code'))}</span>`;
      // ARCH-3437 С11: Koan asked to delete an entry with files; only the human deletes it.
      const request = e.delete_request && typeof e.delete_request === 'object' ? e.delete_request : null;
      if (request) extra += `<span class="chip-status mgr-chip pending entity-delete-request" title="${esc(_mgrUiFmt('entity.delete_request.chip_title', '', {reason: request.reason || '—'}))}">${esc(_mgrUiText('entity.delete_request.chip', 'Koan просит удалить'))}</span>`;
      const keep = request ? `<button class="btn btn-ghost mgr-btn entity-keep" onclick="event.stopPropagation();entityMgr.keep(${e.id}, this)">${esc(_mgrUiText('entity.delete_request.keep', 'Оставить'))}</button>` : '';
      // Date info
      const date = e.created_at ? `<span class="mgr-date">${e.created_at.substring(5, 16)}</span>` : '';
      return `<div class="mgr-row entity-row" onclick="entityMgr.showDetail(${e.id})">
        <span class="mgr-id">#${e.id}</span>
        <button type="button" class="mgr-title mgr-title-button">${esc(e.title||_mgrUiText('entity.untitled', '(без названия)'))}</button>
        <span class="mgr-meta">${extra}${date}</span>
        <span class="mgr-actions">
          ${keep}<button class="btn btn-ghost mgr-btn" onclick="event.stopPropagation();entityMgr.del(${e.id}, this)" title="${esc(_mgrActionLabel('delete_title', 'Удалить'))}">${esc(_mgrActionLabel('delete_title', 'Удалить'))}</button>
        </span>
      </div>`;
    }).join('');
    this._renderPagination();
  },
  _renderPagination() {
    let pag = document.getElementById('entityPagination');
    if (!pag) {
      // Create pagination container after the list
      pag = document.createElement('div');
      pag.id = 'entityPagination';
      pag.className = 'entity-pagination';
      const list = document.getElementById('entityMgrList');
      if (list && list.parentNode) list.parentNode.insertBefore(pag, list.nextSibling);
    }
    const totalPages = Math.max(1, Math.ceil(this.filtered / this.pageSize));
    if (totalPages <= 1 && this.total <= this.pageSize) {
      pag.innerHTML = `<span class="pag-info">${esc(_mgrUiFmt('entity.total', 'Всего: {count}', {count: this.total}))}</span>`;
      return;
    }
    const showingFrom = Math.min((this.page - 1) * this.pageSize + 1, this.filtered);
    const showingTo = Math.min(this.page * this.pageSize, this.filtered);
    const suffix = this.filtered !== this.total
      ? _mgrUiFmt('entity.pagination_filtered_suffix', ' (фильтр из {total})', {total: this.total})
      : '';
    pag.innerHTML = `
      <button class="btn btn-ghost pag-btn" onclick="entityMgr.goPage(1)" ${this.page<=1?'disabled':''}>${_mgrControlIcon('pagination_first', '⇤')}</button>
      <button class="btn btn-ghost pag-btn" onclick="entityMgr.goPage(${this.page-1})" ${this.page<=1?'disabled':''}>${_mgrControlIcon('pagination_prev', '◂')}</button>
      <span class="pag-info">${esc(_mgrUiFmt('entity.pagination', '{from}–{to} из {filtered}{suffix}', {from: showingFrom, to: showingTo, filtered: this.filtered, suffix}))}</span>
      <button class="btn btn-ghost pag-btn" onclick="entityMgr.goPage(${this.page+1})" ${this.page>=totalPages?'disabled':''}>${_mgrControlIcon('pagination_next', '▸')}</button>
      <button class="btn btn-ghost pag-btn" onclick="entityMgr.goPage(${totalPages})" ${this.page>=totalPages?'disabled':''}>${_mgrControlIcon('pagination_last', '⇥')}</button>
    `;
  },
  goPage(p) {
    const totalPages = Math.max(1, Math.ceil(this.filtered / this.pageSize));
    this.page = Math.max(1, Math.min(p, totalPages));
    this.loadEntries();
  },
  setSort(field) {
    if (this.sortBy === field) {
      this.sortOrder = this.sortOrder === 'desc' ? 'asc' : 'desc';
    } else {
      this.sortBy = field;
      this.sortOrder = field === 'title' ? 'asc' : 'desc';
    }
    this.page = 1;
    this.loadEntries();
    // Update sort button visual
    document.querySelectorAll('.entity-sort-btn').forEach(b => {
      b.classList.toggle('active', b.dataset.sort === this.sortBy);
      b.dataset.order = b.dataset.sort === this.sortBy ? this.sortOrder : '';
    });
  },
  onSearchInput(value) {
    clearTimeout(this._searchTimeout);
    this._searchTimeout = setTimeout(() => {
      this.searchQuery = value.trim();
      this.page = 1;
      this.loadEntries();
    }, 300);
  },
  setFilter(field, value) {
    this.filterField = field;
    this.filterValue = value;
    this.page = 1;
    this.loadEntries();
  },
  async search(q) {
    // Backward compat — called from old code paths
    this.searchQuery = q;
    this.page = 1;
    this.loadEntries();
  },
  async showDetail(id) {
    if (!this.currentType) return;
    return this.openEntity(this.currentType, id);
  },
  _closeDetailPanel(panel) {
    if (!panel?.isConnected) return;
    const current = panel.dataset.detailRequest === String(this._detailRequest);
    if (current) ++this._detailRequest;
    panel.remove();
    if (current && panel.dataset.entityType === 'person_profile') window.personMgr?.select?.(null);
    if (current && panel.dataset.entityType === 'person_profile' && typeof workspaceMgr !== 'undefined' && workspaceMgr.active() === 'person') {
      workspaceMgr.open(this._personReturnWorkspace);
      if (this._personReturnFocus?.isConnected && this._personReturnFocus.getClientRects().length) {
        this._personReturnFocus.focus({preventScroll: true});
      }
    }
  },
  _showPersonPanel(panel) {
    if (workspaceMgr.active() !== 'person') {
      this._personReturnWorkspace = workspaceMgr.active();
      this._personReturnFocus = document.activeElement;
    }
    workspaceMgr.open('person');
    panel.querySelector('[data-workspace-heading]')?.focus({preventScroll: true});
    if (window.innerWidth <= 768) {
      document.getElementById('sidebar')?.classList.add('collapsed');
      if (typeof applyMobileSidebarState === 'function') applyMobileSidebarState();
    }
  },
  _openDetailPanel(entry, type = this.currentType) {
    // Remove existing panel
    const old = document.getElementById('entityDetailPanel');
    if (old) {
      old.remove();
      if (old.dataset.entityType === 'person_profile' && type !== 'person_profile' && workspaceMgr.active() === 'person') {
        workspaceMgr.open(this._personReturnWorkspace);
      }
    }

    const panel = document.createElement('div');
    panel.id = 'entityDetailPanel';
    panel.className = 'entity-detail-panel';
    panel.dataset.entityType = type;
    window.personMgr?.select?.(type === 'person_profile' ? entry.id : null);
    panel.dataset.entityId = String(entry.id);
    panel.dataset.detailRequest = String(this._detailRequest);

    const dataStr = entry.data ? JSON.stringify(entry.data, null, 2) : '{}';
    const typeDef = this.types.find(t => t.type === type);
    const typeTitle = typeDef ? `${typeDef.icon || ''} ${typeDef.title}` : type;
    const hasPersonHistory = type === 'person_profile';
    const personName = _personText(entry.title) || _mgrUiText('entity.detail.person_page_title', 'Человек');
    const personInitial = Array.from(personName.trim())[0] || '';
    const personHero = hasPersonHistory ? `<div class="person-page-heading">
      <span class="person-page-avatar" aria-hidden="true">${esc(/^[\p{L}\p{N}]$/u.test(personInitial) ? personInitial.toLocaleUpperCase() : '·')}</span>
      <h2>${esc(personName)}</h2>
    </div>` : '';
    const personCardSection = hasPersonHistory ? `
          <div class="detail-section person-card-section">
            <label>${esc(_personUiText('card_label', 'Карточка человека'))}</label>
            <div id="_dp_person_card" tabindex="-1" aria-live="polite" aria-busy="true">${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>
          </div>
        ` : '';

    // Build data fields display
    let dataFields = '';
    if (entry.data && typeof entry.data === 'object') {
      const pairs = Object.entries(entry.data);
      if (pairs.length > 0) {
        dataFields = '<div class="detail-fields">' + pairs.map(([k, v]) => {
          const val = typeof v === 'object' ? JSON.stringify(v, null, 1) : String(v || '');
          const displayVal = val.length > 200 ? val.substring(0, 200) + '…' : val;
          return `<div class="detail-field">
            <span class="detail-field-key">${esc(k)}</span>
            <span class="detail-field-val">${esc(displayVal)}</span>
          </div>`;
        }).join('') + '</div>';
      }
    }
    const detailTabs = hasPersonHistory ? `
        <div class="detail-tabs segmented" role="group" aria-label="${esc(_personUiText('history.tabs', 'Сведения о записи'))}">
          <button class="detail-tab segmented-item active" aria-pressed="true" data-detail-tab-btn="overview">${esc(_personUiText('history.overview', 'Обзор'))}</button>
          <button class="detail-tab segmented-item" aria-pressed="false" data-detail-tab-btn="history">${esc(_personUiText('history.label', 'История состояния'))}</button>
        </div>
      ` : '';
    const personHistorySection = hasPersonHistory ? `
        <div class="detail-tab-panel detail-tab-hidden" data-detail-tab-panel="history">
          <div class="detail-section detail-history-section">
            <label>${esc(_personUiText('history.label', 'История состояния'))}</label>
            <div class="detail-history-list" id="_dp_history_list" tabindex="-1" aria-live="polite" aria-busy="true">${esc(_personUiText('history.loading', 'Загрузка…'))}</div>
          </div>
        </div>
      ` : '';

    panel.innerHTML = `
      <div class="detail-header">
        <span class="detail-type" ${hasPersonHistory ? 'role="heading" aria-level="1" tabindex="-1" data-workspace-heading' : ''}>${esc(hasPersonHistory ? _mgrUiText('entity.detail.person_page_title', 'Человек') : typeTitle)}</span>
        <span class="detail-id">#${esc(String(entry.id))}</span>
        <button type="button" class="detail-close" data-detail-close aria-label="${esc(_mgrCommonText('close', 'Закрыть'))}">${esc(_mgrCommonText('close_icon', '×'))}</button>
      </div>
      <div class="detail-body">
        ${personHero}
        ${detailTabs}
        <div class="detail-tab-panel" data-detail-tab-panel="overview">
          ${personCardSection}
          ${hasPersonHistory ? '<div class="person-record-editor">' : ''}
          <div class="detail-section">
            <label>${esc(_mgrCommonText('title_label', 'Название'))}</label>
            <input id="_dp_title" value="${esc(entry.title||'')}">
          </div>
          <div class="detail-section">
            <label>${esc(_mgrCommonText('description_label', 'Описание'))}</label>
            <textarea id="_dp_desc" rows="4">${esc(entry.description||'')}</textarea>
          </div>
          ${dataFields ? `<div class="detail-section"><label>${esc(_mgrUiText('entity.detail.data_label', 'Данные'))}</label>${dataFields}</div>` : ''}
          <div class="detail-section detail-json-section">
            <label onclick="this.nextElementSibling.classList.toggle('collapsed')">${esc(_mgrUiText('entity.detail.json_label', 'JSON ▾'))}</label>
            <textarea id="_dp_json" class="detail-json collapsed" rows="8">${esc(dataStr)}</textarea>
          </div>
          <div class="detail-dates">
            ${esc(_mgrUiFmt('entity.detail.created_updated', 'создано: {created} · обновлено: {updated}', {created: entry.created_at || '?', updated: entry.updated_at || '?'}))}
          </div>
          ${hasPersonHistory ? '</div>' : ''}
        </div>
        ${personHistorySection}
      </div>
      <div class="detail-actions">
        <button class="btn btn-default" data-detail-close>${esc(_mgrCommonText('close', 'Закрыть'))}</button>
        <button class="btn btn-danger" id="_dp_delete">${esc(_mgrCommonText('delete', 'Удалить'))}</button>
        <button class="btn btn-primary" id="_dp_save">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
      </div>
    `;

    const personRoot = document.getElementById('workspacePanelPerson');
    (hasPersonHistory ? personRoot : document.body).appendChild(panel);
    panel.querySelectorAll('[data-detail-close]').forEach(button => {
      button.onclick = () => this._closeDetailPanel(panel);
    });
    panel.querySelector('#_dp_delete').onclick = () => this._detailDelete(entry.id, type, panel);
    if (hasPersonHistory) {
      this._showPersonPanel(panel);
      panel.querySelectorAll('[data-detail-tab-btn]').forEach((btn) => {
        btn.onclick = () => this._setDetailTab(panel, btn.dataset.detailTabBtn);
      });
      this._setDetailTab(panel, 'overview');
      this._loadPersonStateHistory(entry.id, panel, entry);
      this._loadPersonCard(entry.id, panel, entry);
    }
    // Animate in
    requestAnimationFrame(() => panel.classList.add('open'));

    panel.querySelector('#_dp_save').onclick = async () => {
      const saveBtn = panel.querySelector('#_dp_save');
      if (saveBtn.disabled) return;
      let data = {};
      try { data = JSON.parse(panel.querySelector('#_dp_json').value); } catch(e) { return showToast(_mgrUiText('entity.detail.invalid_json', 'Невалидный JSON'), 'error'); }
      saveBtn.disabled = true;
      saveBtn.classList.add('btn-processing');
      try {
        const response = await fetch(`/api/entities/${encodeURIComponent(type)}/update`, {
          method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({id: entry.id, title: panel.querySelector('#_dp_title').value, description: panel.querySelector('#_dp_desc').value, data})
        });
        const payload = await response.json();
        if (!response.ok || !(payload.ok === true || payload.success === true) || payload.entry?.success === false) {
          throw new Error(payload.error || payload.entry?.error || `HTTP ${response.status}`);
        }
        if (panel.isConnected) {
          this._closeDetailPanel(panel);
          if (this.currentType === type) this.loadEntries();
        }
        showToast(_mgrUiText('entity.detail.saved', 'Сохранено'), 'success');
      } catch (error) { showToast(_mgrUiError(error.message || error), 'error'); }
      finally { saveBtn.classList.remove('btn-processing'); saveBtn.disabled = false; }
    };
  },
  _setDetailTab(panel, tabName) {
    panel.querySelectorAll('[data-detail-tab-btn]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.detailTabBtn === tabName);
      btn.setAttribute('aria-pressed', String(btn.dataset.detailTabBtn === tabName));
    });
    panel.querySelectorAll('[data-detail-tab-panel]').forEach((section) => {
      section.classList.toggle('detail-tab-hidden', section.dataset.detailTabPanel !== tabName);
    });
  },
  _validPersonStateHistory(history) {
    return Array.isArray(history) && history.every(item => item && typeof item === 'object'
      && !Array.isArray(item) && typeof item.action === 'string' && item.action.trim());
  },
  async _loadPersonStateHistory(id, panel, entry, focusAfter = false) {
    const container = panel.querySelector('#_dp_history_list');
    if (!container) return;
    const request = (container._historyRequest || 0) + 1;
    container._historyRequest = request;
    const isCurrent = () => panel.isConnected && container.isConnected && container._historyRequest === request;
    container.setAttribute('aria-busy', 'true');
    container.textContent = _personUiText('history.loading', 'Загрузка…');
    try {
      const response = await fetch(`/api/person/${encodeURIComponent(id)}/state_history`);
      if (!response.ok) throw new Error('history unavailable');
      const payload = await response.json();
      if (!this._validPersonStateHistory(payload?.state_history)) throw new Error('invalid history');
      if (isCurrent()) container.innerHTML = this._renderStateHistory(payload.state_history);
    } catch (_) {
      if (isCurrent()) {
        const saved = entry?.data?.state_history;
        const hasSaved = this._validPersonStateHistory(saved) && saved.length > 0;
        const message = hasSaved
          ? _personUiText('history.saved', 'Не удалось обновить историю. Показаны данные карточки.')
          : _personUiText('history.unavailable', 'Не удалось загрузить историю состояния.');
        container.innerHTML = `<div class="detail-history-notice" role="alert">${esc(message)}</div>
          <button type="button" class="btn btn-secondary" data-history-retry>${esc(_personUiText('history.retry', 'Повторить'))}</button>
          ${hasSaved ? this._renderStateHistory(saved) : ''}`;
        container.querySelector('[data-history-retry]').onclick = () => this._loadPersonStateHistory(id, panel, entry, true);
      }
    } finally {
      if (isCurrent()) {
        container.setAttribute('aria-busy', 'false');
        if (focusAfter && !container.closest('.detail-tab-hidden') && document.activeElement === document.body) {
          container.focus({preventScroll: true});
        }
      }
    }
  },
  _renderStateHistory(history) {
    if (!this._validPersonStateHistory(history)) return '';
    if (history.length === 0) {
      return `<div class="detail-history-empty">${esc(_personUiText('history.empty', 'Переходов пока нет'))}</div>`;
    }
    return history.map((item) => {
      const action = _personUiText(`history.actions.${item.action}`, _personUiText('history.other_action', 'Изменение состояния'));
      const reasonText = _personText(item.reason);
      const reason = reasonText ? _personUiText(`history.reasons.${reasonText}`, reasonText) : '';
      const refs = Array.isArray(item.source_refs) ? item.source_refs.filter(ref => typeof ref === 'string' && ref.trim()) : [];
      return `<div class="detail-history-item">
        <div class="detail-history-action">${esc(action)}</div>
        ${reason ? `<div class="detail-history-reason">${esc(reason)}</div>` : ''}
        ${refs.length ? `<div class="detail-history-refs">${esc(refs.join(' · '))}</div>` : ''}
      </div>`;
    }).join('');
  },
  async _detailDelete(id, type = this.currentType, panel = document.getElementById('entityDetailPanel')) {
    if (!panel?.isConnected || panel.dataset.deletePending === 'true') return;
    panel.dataset.deletePending = 'true';
    try {
      const confirmed = await showAppConfirm(
        _mgrUiFmt('entity.detail.delete_confirm', 'Удалить запись #{id}?', {id}),
        {
          title: _mgrCommonText('delete', 'Удалить'),
          confirmLabel: _mgrCommonText('delete', 'Удалить'),
          cancelLabel: _mgrCommonText('cancel', 'Отмена'),
        },
      );
      if (!confirmed || !panel.isConnected) return;
      const response = await fetch(`/api/entities/${encodeURIComponent(type)}/delete`, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id})
      });
      const payload = await response.json();
      if (!response.ok || !(payload.ok === true || payload.success === true)) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      if (panel.isConnected) {
        this._closeDetailPanel(panel);
        if (this.currentType === type) this.loadEntries();
      }
      showToast(_mgrUiFmt('entity.detail.deleted', 'Удалено #{id}', {id}), 'success');
    } catch(e) { showToast(_mgrUiError(e.message || e), 'error'); }
    finally { panel.dataset.deletePending = 'false'; }
  },
  _validPersonCard(detail) {
    const record = value => value && typeof value === 'object' && !Array.isArray(value);
    return record(detail) && detail.success !== false && record(detail.profile)
      && ['identifiers', 'episodes', 'actions'].every(key => detail[key] === undefined || Array.isArray(detail[key]))
      && (detail.explain == null || record(detail.explain));
  },
  async _loadPersonCard(id, panel, entry, focusAfter = false) {
    const container = panel.querySelector('#_dp_person_card');
    if (!container) return;
    const request = (container._cardRequest || 0) + 1;
    container._cardRequest = request;
    const isCurrent = () => panel.isConnected && container.isConnected && container._cardRequest === request;
    container.setAttribute('aria-busy', 'true');
    container.textContent = _personUiText('card.loading', 'Загрузка…');
    try {
      const r = await fetch(`/api/person/${encodeURIComponent(id)}`);
      if (!r.ok) throw new Error('person unavailable');
      const d = await r.json();
      if (!this._validPersonCard(d)) throw new Error('invalid person');
      if (!isCurrent()) return;
      container.innerHTML = this._renderPersonCard(d, entry);
      if (!container.textContent.trim()) container.textContent = _personUiText('card.empty', 'Сведений пока нет.');
      container.querySelectorAll('[data-person-action]').forEach(button => {
        button.onclick = () => this.runPersonAction(id, button.dataset.personAction, panel);
      });
    } catch (_) {
      if (isCurrent()) {
        container.innerHTML = `<div class="detail-history-notice" role="alert">${esc(_personUiText('card.unavailable', 'Не удалось загрузить карточку человека.'))}</div>
          <button type="button" class="btn btn-secondary" data-person-retry>${esc(_personUiText('card.retry', 'Повторить'))}</button>`;
        container.querySelector('[data-person-retry]').onclick = () => this._loadPersonCard(id, panel, entry, true);
      }
    } finally {
      if (isCurrent()) {
        container.setAttribute('aria-busy', 'false');
        if (focusAfter && document.activeElement === document.body && container.getClientRects().length) {
          container.focus({preventScroll:true});
        }
      }
    }
  },
  _renderPersonCard(detail, entry) {
    const profile = detail?.profile || entry?.data || {};
    const episodes = _personRecords(detail?.episodes);
    const identifiers = _personRecords(detail?.identifiers);
    const explain = detail?.explain || {};
    const actions = _personRecords(detail?.actions);
    const summaryMedium = _personText(detail?.summary_medium || profile.summary_medium);
    const summaryShort = _personText(profile.summary_short);
    const actionHtml = actions.length
      ? `<div class="person-detail-actions">${actions.map(action => {
          const id = _personText(action.id);
          const label = _personUiText('actions.'+id, _personText(action.label) || _personUiText('action', 'Действие'));
          const allowed = !action.locked && ['forget', 'blacklist_conversations', 'unblacklist_conversations'].includes(id);
          return allowed
            ? `<button class="btn btn-default" type="button" data-person-action="${esc(id)}">${esc(label)}</button>`
            : `<button class="btn btn-default" type="button" disabled title="${esc(_personUiText('unavailable', 'Действие недоступно'))}">${esc(label)}</button>`;
        }).join('')}</div>`
      : '';
    const identifierHtml = identifiers.filter(item => _personText(item.value_redacted)).map(item => (
      `<div class="detail-history-item"><div class="detail-history-action">${esc(_personUiText('identifiers.'+_personText(item.identifier_type), _personUiText('identifier', 'Идентификатор')))}</div><div class="detail-history-reason">${esc(item.value_redacted)}</div></div>`
    )).join('');
    const episodeHtml = episodes.slice(0, 8).map(item => {
      const rawId = Number(item.episode_id);
      const episodeId = Number.isSafeInteger(rawId) && rawId > 0
        && (typeof item.episode_id === 'number' || typeof item.episode_id === 'string') ? rawId : 0;
      const openAction = episodeId ? `onclick="entityMgr.openEntity('episode', ${episodeId})"` : '';
      const tag = episodeId ? 'button' : 'div';
      const date = _personTimestamp(item.ts_end);
      const title = _personText(item.summary) || _personText(item.title) || `${_personUiText('episode', 'Эпизод')}${episodeId ? ' №'+episodeId : ''}`;
      const role = _personText(item.role_in_episode);
      const score = _personScore(item.relevance_score);
      const metadata = [role ? _personUiText('roles.'+role, _personUiText('other_role', 'Другая роль')) : '', score].filter(Boolean).join(' · ');
      return `<${tag} class="detail-history-item person-episode${episodeId ? ' detail-history-link' : ''}${date ? ' has-date' : ''}" ${episodeId ? 'type="button"' : ''} ${openAction}>
        ${date ? `<time class="person-episode-date" datetime="${esc(date.iso)}" title="${esc(date.full)}" aria-label="${esc(date.full)}">${esc(date.short)}</time>` : ''}
        <span class="person-episode-copy"><span class="detail-history-action">${esc(title)}</span>
        ${metadata ? `<span class="detail-history-reason">${esc(metadata)}</span>` : ''}</span>
      </${tag}>`;
    }).join('');
    const families = _personRecords(explain?.confidence_breakdown?.families).map(item => {
          const score = _personScore(item.score);
          return score ? `${_personUiText('families.'+_personText(item.family), _personUiText('other_source', 'Другой источник'))}: ${score}` : '';
        }).filter(Boolean).join(' · ');
    const explanation = _personText(explain.explanation);
    const fields = [
      ['status', _personText(profile.status) ? _personUiText('statuses.'+profile.status, _personUiText('unknown_status', 'Неизвестный статус')) : ''],
      ['importance_score', _personScore(profile.importance_score)],
      ['identity_confidence', _personScore(profile.identity_confidence)],
      ['primary_area', _personText(profile.primary_area)],
    ].filter(([,value]) => value !== '').map(([key,value]) => (
      `<div class="detail-field"><span class="detail-field-key">${esc(_personUiText('fields.'+key, key))}</span><span class="detail-field-val">${esc(value)}</span></div>`
    )).join('');
    return `
      ${summaryShort ? `<div class="task-desc"><strong>${esc(summaryShort)}</strong></div>` : ''}
      ${summaryMedium ? `<div class="task-desc">${esc(summaryMedium)}</div>` : ''}
      ${identifierHtml || fields || explanation || families || episodeHtml ? '<div class="person-card-grid">' : ''}
      ${identifierHtml ? `<div class="detail-section person-content-card"><label>${esc(_personUiText('identifiers_label', 'Идентификаторы'))}</label>${identifierHtml}</div>` : ''}
      ${fields || explanation || families ? `<div class="person-card-column">
      ${fields ? `<div class="detail-fields person-content-card">${fields}</div>` : ''}
      ${explanation || families ? `<div class="detail-section person-content-card"><label>${esc(_personUiText('explain_label', 'Основания'))}</label>
        ${explanation ? `<div class="task-desc">${esc(explanation)}</div>` : ''}
        ${families ? `<div class="task-desc">${esc(families)}</div>` : ''}
      </div>` : ''}
      </div>` : ''}
      ${episodeHtml ? `<div class="detail-section person-content-card person-episodes"><label>${esc(_personUiText('episodes_label', 'Последние эпизоды'))}</label>${episodeHtml}</div>` : ''}
      ${identifierHtml || fields || explanation || families || episodeHtml ? '</div>' : ''}
      ${actionHtml}
    `;
  },
  async runPersonAction(personId, actionId, panel = document.getElementById('entityDetailPanel')) {
    if (!panel?.isConnected || panel.dataset.entityType !== 'person_profile' ||
        panel.dataset.entityId !== String(personId) || panel.dataset.personActionPending === 'true' ||
        !['forget', 'blacklist_conversations', 'unblacklist_conversations'].includes(actionId)) return;
    panel.dataset.personActionPending = 'true';
    panel.setAttribute('aria-busy', 'true');
    try {
      if (actionId === 'forget') {
        const previewRes = await fetch(`/api/person/${personId}/forget_preview`);
        const preview = await previewRes.json();
        if (!panel.isConnected || workspaceMgr.active() !== 'person') return;
        if (!previewRes.ok || !preview.success) throw new Error(preview.error || `HTTP ${previewRes.status}`);
        const confirmed = await showAppConfirm(
          preview.summary || _personUiText('forget_question', 'Забыть этого человека?'),
          {
            title: _personUiText('forget_title', 'Забыть человека'),
            confirmLabel: _personUiText('actions.forget', 'Забыть'),
            cancelLabel: _mgrCommonText('cancel', 'Отмена'),
          },
        );
        if (!confirmed || !panel.isConnected) return;
        const actionRes = await fetch(`/api/person/${personId}/action`, {
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({action:'forget'})
        });
        const payload = await actionRes.json();
        if (!actionRes.ok || !payload.success) throw new Error(payload.error || `HTTP ${actionRes.status}`);
        if (panel.isConnected) {
          this._closeDetailPanel(panel);
          if (this.currentType === 'person_profile') await this.loadEntries();
        }
        showToast(payload.summary || _personUiText('forgotten', 'Данные человека удалены'), 'success');
      } else {
        const actionRes = await fetch(`/api/person/${personId}/action`, {
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({action: actionId})
        });
        const payload = await actionRes.json();
        if (!actionRes.ok || !payload.success) throw new Error(payload.error || `HTTP ${actionRes.status}`);
        if (panel.isConnected) await this._loadPersonCard(personId, panel, {id:personId});
        showToast(
          payload.conversation_blacklisted
            ? _personUiText('conversations_blocked', 'Подробности бесед исключены')
            : _personUiText('conversations_restored', 'Подробности бесед восстановлены'),
          'success',
        );
      }
    } catch (e) {
      showToast(_mgrUiError(e.message || e), 'error');
    } finally {
      panel.dataset.personActionPending = 'false';
      panel.removeAttribute('aria-busy');
    }
  },
  // Open entity detail from anywhere (chat, feed, etc.)
  async openEntity(typeId, entryId) {
    const request = ++this._detailRequest;
    const workspace = typeof workspaceMgr !== 'undefined' ? workspaceMgr.active() : null;
    const navigation = workspace === null ? null : workspaceMgr.navigationVersion();
    this.currentType = typeId;
    const existing = document.getElementById('entityDetailPanel');
    if (typeId === 'person_profile' && existing?.dataset.entityType === typeId &&
        existing.dataset.entityId === String(entryId)) {
      existing.dataset.detailRequest = String(request);
      this._showPersonPanel(existing);
      return;
    }
    try {
      const r = await fetch(`/api/entities/${encodeURIComponent(typeId)}/${entryId}`);
      const d = await r.json();
      if (request !== this._detailRequest || (navigation !== null && workspaceMgr.navigationVersion() !== navigation)) return;
      if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
      if (d.entry) this._openDetailPanel(d.entry, typeId);
      else showToast(_mgrUiText('entity.not_found', 'Не найдено'), 'error');
    } catch(e) {
      if (request === this._detailRequest && (navigation === null || workspaceMgr.navigationVersion() === navigation)) {
        showToast(_mgrUiError(e.message), 'error');
      }
    }
  },
  showCreate() {
    if (!this.currentType) return;
    const typeDef = this.types.find(t => t.type === this.currentType);
    const templateJson = JSON.stringify(_mgrEntityCreateTemplate(typeDef, this.currentType), null, 2);
    const m = document.createElement('div');
    m.className = 'mgr-modal';
    m.innerHTML = `<div class="modal-body">
      <h3>${esc(_mgrUiFmt('entity.create.title', 'Новая запись — {type}', {type: this.currentType}))}</h3>
      <label>${esc(_mgrCommonText('title_label', 'Название'))}</label><input id="_et" value="">
      <label>${esc(_mgrCommonText('description_label', 'Описание'))}</label><textarea id="_ed" rows="3"></textarea>
      <label>${esc(_mgrUiText('entity.create.data_label', 'Данные (JSON)'))}</label><textarea id="_ej" rows="10" class="mgr-json-input">${esc(templateJson)}</textarea>
      <div class="modal-actions">
        <button class="btn btn-default" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn btn-primary" id="_esave">${esc(_mgrCommonText('create', 'Создать'))}</button>
      </div>
    </div>`;
    document.body.appendChild(m);
    m.querySelector('#_esave').onclick = async () => {
      let data = {};
      try { data = JSON.parse(m.querySelector('#_ej').value); } catch(e) { return showToast(_mgrUiText('entity.detail.invalid_json', 'Невалидный JSON'), 'error'); }
      await fetch(`/api/entities/${encodeURIComponent(this.currentType)}/create`, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({title: m.querySelector('#_et').value, description: m.querySelector('#_ed').value, data})
      });
      m.remove();
      this.loadEntries();
      showToast(_mgrUiText('entity.create.created', 'Создано'), 'success');
    };
    m.addEventListener('click', (e) => { if (e.target === m) m.remove(); });
    m.querySelector('#_et').focus();
  },
  async del(id, btn) {
    if (!this.currentType) return;
    if (_mgrArmDeleteButton(btn, _mgrActionLabel('confirm_delete_title', 'Нажмите ещё раз'))) return;
    try {
      const r = await fetch(`/api/entities/${encodeURIComponent(this.currentType)}/delete`, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id})
      });
      const d = await r.json().catch(()=>({}));
      if (!r.ok) { showToast(_mgrUiError(d.error || r.status), 'error'); return; }
      await this.loadEntries();
      const key = Array.isArray(d.files_removed) && d.files_removed.length ? 'entity.files_removed' : 'entity.detail.deleted';
      showToast(_mgrUiFmt(key, 'Удалено #{id}', {id}), 'success');
    } catch(e) { showToast(_mgrUiError(e), 'error'); }
  },
  async keep(id, btn) {
    if (!this.currentType) return;
    if (btn) btn.disabled = true;
    try {
      const r = await fetch(`/api/entities/${encodeURIComponent(this.currentType)}/keep`, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id})
      });
      const d = await r.json().catch(()=>({}));
      if (!r.ok) { showToast(_mgrUiError(d.error || r.status), 'error'); return; }
      await this.loadEntries();
      showToast(_mgrUiFmt('entity.delete_request.kept', 'Оставлено #{id}', {id}), 'success');
    } catch(e) { showToast(_mgrUiError(e), 'error'); }
    finally { if (btn?.isConnected) btn.disabled = false; }
  }
};

if (typeof window !== 'undefined') {
  Object.assign(window, {stackMgr, taskMgr, reviewMgr, userReqMgr, kernelMgr, entityMgr});
}
