// ═══════════════════════════════════════════════════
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

function _mgrStatusIcon(status, fallback = '') {
  return _mgrStatusConfig(status).icon || fallback;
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
  return _mgrEntityUi().action_labels?.[key] || fallback;
}

function _mgrActionIcon(key, fallback) {
  return _mgrEntityUi().action_icons?.[key] || fallback;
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
  return value == null || value === '' ? fallback : value;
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

function _mgrDefaultIcon(key, fallback) {
  return _mgrUiPath(`common.default_icons.${key}`) || fallback;
}

function _mgrDestructiveAction() {
  return _mgrUiPath('common.destructive_action') || {};
}

function _mgrArmDeleteButton(btn, confirmTitle) {
  const cfg = _mgrDestructiveAction();
  if (typeof armConfirmButton !== 'function') return false;
  return armConfirmButton(btn, {
    defaultLabel: cfg.default_label || '✕',
    confirmLabel: cfg.confirm_label || '❌',
    timeoutMs: cfg.timeout_ms || 3000,
    defaultTitle: _mgrActionLabel('delete_title', 'Удалить'),
    confirmTitle,
  });
}

function _mgrReviewTypeLabel(reviewType) {
  return _mgrUiText(`review.type_labels.${reviewType}`, _mgrUiText('review.type_labels.default', '📋 Задача'));
}

function _mgrReviewTypeIcon(reviewType, fallback = '') {
  return _mgrUiText(`review.type_icons.${reviewType}`, _mgrUiText('review.type_icons.default', fallback));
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
  return _mgrUserReqConfig().labels?.[key] || fallback;
}

function _mgrUserReqAction(key, fallback) {
  return _mgrUserReqConfig().actions?.[key] || fallback;
}

function _mgrUserReqDecisionLabel(key, fallback) {
  return _mgrUserReqConfig().decision_labels?.[key] || fallback;
}

function _mgrUserReqMessage(key, fallback) {
  return _mgrUserReqConfig().messages?.[key] || fallback;
}

function _mgrUserReqMeta(key, fallback) {
  return _mgrUserReqConfig().meta?.[key] || fallback;
}

function _mgrUserReqTabBadgeIcon(fallback = '') {
  return _mgrUserReqConfig().tab_badge_icon || fallback;
}

function _mgrEntityQualityIcon(quality, fallback = '') {
  return _mgrUiPath(`entity.quality_icons.${quality}`) || fallback;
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
    const powerLabel = _mgrUiText('stack.power_label', '⚡ Мощность');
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
      <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.cycles', '🔄 Циклы'))}: <b>${this.data.cycle_counter||0}</b></span>
      <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.dispatch', '📤 Диспатч'))}: <b>${this.data.dispatch_counter||0}</b></span>
      <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.consecutive_reflects', '💭 Подряд'))}: <b>${this.data.consecutive_reflects||0}</b></span>
    </div>`;

    const strategy = this.data.current_strategy || {};
    const counters = this.data.research_counters || {};
    if (strategy.focus_mode || Object.keys(counters).length) {
      html += `<div class="stack-balancer-bar" style="margin-top:8px">
        ${strategy.focus_mode ? `<span class="stack-bal-item">${esc(_mgrUiText('stack.summary.focus', '🧠 Фокус'))}: <b>${esc(strategy.focus_mode)}</b></span>` : ''}
        ${strategy.study_bias ? `<span class="stack-bal-item">${esc(_mgrUiText('stack.summary.bias', '🎯 Смещение'))}: <b>${esc(strategy.study_bias)}</b></span>` : ''}
        <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.topics', '🧩 Темы'))}: <b>${(strategy.reflection_topics||[]).length}</b></span>
        <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.profiles', '🧭 Профили'))}: <b>${counters.resource_profiles||0}</b></span>
        <span class="stack-bal-item">${esc(_mgrUiText('stack.summary.observations', '📥 Наблюдения'))}: <b>${counters.resource_observations||0}</b></span>
      </div>`;
      if (strategy.rationale) {
        html += `<div class="mgr-empty" style="margin:8px 0 14px 0;text-align:left">${esc(strategy.rationale)}</div>`;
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
        fillBar = `<div class="stack-fill-bar"><div class="stack-fill-inner" style="width:${pct}%"></div></div>`;
      }

      html += `<div class="stack-card${enabledCls}" onclick="stackMgr.toggleExpand('${mode}')">
        <div class="stack-card-header">
          <span class="stack-expand-icon">${expandIcon}</span>
          <span class="stack-icon">${s.icon||_mgrDefaultIcon('collection', '📦')}</span>
          <span class="stack-title">${esc(s.title||mode)}</span>
          <span class="stack-pending">${pending > 0 ? pending : ''}</span>
          ${weight ? `<span class="stack-weight" title="${esc(_mgrUiText('stack.titles.weight', 'Вес'))}">${weight}</span>` : ''}
          ${interval ? `<span class="stack-interval" title="${esc(_mgrUiText('stack.titles.interval', 'Интервал (циклы)'))}" onclick="event.stopPropagation();stackMgr.editTiming('${mode}', ${s.interval}, ${minSec})">${interval}</span>` : ''}
          ${minSecLabel ? `<span class="stack-min-sec" title="${esc(_mgrUiText('stack.titles.min_pause', 'Мин. пауза между запусками'))}" onclick="event.stopPropagation();stackMgr.editTiming('${mode}', ${s.interval}, ${minSec})">⏱${minSecLabel}</span>` : ''}
          <span class="stack-type-badge ${s.type}">${s.type === 'periodic' ? 'T' : 'W'}</span>
          <span class="stack-actions">
            <span class="koan-toggle${s.enabled ? ' on' : ''}" onclick="event.stopPropagation();stackMgr.toggleEnable('${mode}')" title="${esc(s.enabled ? _mgrUiText('stack.titles.disable', 'Выключить') : _mgrUiText('stack.titles.enable', 'Включить'))}"></span>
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
            <button class="btn primary" onclick="event.stopPropagation();stackMgr.showCreateItem('${mode}')">+</button>
            <select class="stack-item-filter" onchange="stackMgr.itemFilter=this.value;stackMgr.renderItems('${mode}')">
              <option value="">${esc(_mgrUiText('stack.meta.all_statuses', 'Все'))}</option>
              ${_mgrStatusOptions('stack_item_filter_statuses', this.itemFilter, ['pending', 'in_progress', 'done', 'failed', 'paused'], 'label')}
            </select>
            <button class="btn danger" onclick="event.stopPropagation();stackMgr.clearDone('${mode}')">${esc(_mgrActionLabel('clear_done', 'Clear'))}</button>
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
        <span class="mgr-title">${_mgrStatusIcon(i.status)} ${esc(i.title||i.description||'')}</span>
        <span class="mgr-badge ${i.priority||''}">${esc(_mgrPriorityText(i.priority, 'code'))}</span>
        <span class="mgr-badge ${i.status||''}">${esc(_mgrStatusText(i.status, 'code'))}</span>
        <span class="mgr-actions">
          <button class="mgr-btn" onclick="event.stopPropagation();stackMgr.showEditItem('${mode}', ${i.id})" title="${esc(_mgrActionLabel('edit_title', 'Редактировать'))}">${esc(_mgrActionIcon('edit', '✏'))}</button>
          <button class="mgr-btn" onclick="event.stopPropagation();stackMgr.delItem('${mode}', ${i.id}, this)" title="${esc(_mgrActionLabel('delete_title', 'Удалить'))}">${esc(_mgrActionIcon('delete', '✕'))}</button>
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
      <label style="margin-top:12px">${esc(_mgrUiText('stack.timing_modal.min_pause_label', 'Мин. пауза (секунды)'))}</label>
      <input type="number" id="_minSecVal" value="${currentMinSec}" min="0" max="86400" step="60">
      <div class="modal-hint">${esc(_mgrUiText('stack.timing_modal.min_pause_hint', 'Минимальное реальное время между запусками. 0 = без ограничения'))}</div>
      <div class="modal-actions">
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn primary" id="_intSave">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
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
      const icon = s.icon || _mgrDefaultIcon('collection', '📦');
      const title = s.title || mode;
      rows += `<div class="weight-row">
        <span>${icon} ${esc(title)}</span>
        <input type="number" id="_w_${mode}" value="${(w*100).toFixed(1)}" min="0" max="80" step="1" style="width:70px">
        <span>%</span>
      </div>`;
    }
    const skippedNote = skipped > 0
      ? `<div style="font-size:11px;color:var(--text-dim);margin-top:6px">${esc(_mgrUiText('stack.weights_modal.skipped', 'Скрыто (выключены или работают по интервалу): ' + skipped))}</div>`
      : '';
    m.innerHTML = `<div class="modal-body">
      <h3>${esc(_mgrUiText('stack.weights_modal.title', 'Веса стеков'))}</h3>
      <div style="font-size:12px;color:var(--text-dim);margin-bottom:10px">${esc(_mgrUiText('stack.weights_modal.hint', 'Сумма должна быть ~100%'))}</div>
      ${rows}
      ${skippedNote}
      <div class="modal-actions">
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn primary" id="_wsave">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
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
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn primary" id="_sisave">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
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
      html += `<div class="autonomy-group" style="margin-bottom:6px">
        <div class="autonomy-group-title" style="font-size:11px;color:var(--text-faint);padding:4px 8px;text-transform:uppercase;letter-spacing:0.5px">${esc(catLabels[cat] || cat)}</div>`;
      for (const f of groups[cat]) {
        const onCls = f.enabled ? ' on' : '';
        const subtitle = f.description ? `<div class="autonomy-desc" style="font-size:11px;color:var(--text-faint);margin-top:2px">${esc(f.description)}</div>` : '';
        html += `<div class="stack-card${f.enabled ? ' enabled' : ''}" style="padding:6px 8px">
          <div class="stack-header" style="display:flex;align-items:center;gap:6px">
            <div style="flex:1;min-width:0">
              <div class="stack-name" style="font-size:13px">${esc(f.label || f.key)}</div>
              ${subtitle}
            </div>
            <span class="koan-toggle${onCls}" onclick="autonomyMgr.toggle('${esc(f.key)}', ${!f.enabled})" title="${f.enabled ? 'Выключить' : 'Включить'}"></span>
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
        <span class="mgr-title">${_mgrStatusIcon(t.status)} ${esc(t.title||'')}</span>
        <span class="mgr-badge ${t.priority||''}">${esc(_mgrPriorityText(t.priority, 'code'))}</span>
        <span class="mgr-badge ${t.status||''}">${esc(_mgrStatusText(t.status, 'code'))}</span>
        <span class="mgr-actions">
          <button class="mgr-btn" onclick="event.stopPropagation();taskMgr.showEdit(${t.id})" title="${esc(_mgrActionLabel('edit_title', 'Редактировать'))}">${esc(_mgrActionIcon('edit', '✏'))}</button>
          <button class="mgr-btn" onclick="event.stopPropagation();taskMgr.del(${t.id}, this)" title="${esc(_mgrActionLabel('delete_title', 'Удалить'))}">${esc(_mgrActionIcon('delete', '✕'))}</button>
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
      btn.textContent = _mgrUiFmt('task.clear_confirm', '❌ Удалить {count}?', {count: done.length});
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
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn primary" id="_msave">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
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
      const resultBadge = d.result ? `<span class="mgr-badge ${d.result}">${d.result}</span>` : '';
      const verdict = d.verdict ? `<div style="font-size:11px;color:var(--text-dim);margin-top:3px;white-space:pre-wrap">${esc(d.verdict.substring(0,200))}</div>` : '';
      const question = d.user_question
        ? `<div style="font-size:11px;color:var(--yellow);margin-top:3px">${esc(_mgrUiText('review.question_prefix', '❓'))} ${esc(d.user_question.substring(0,120))}</div>`
        : '';
      return `<div class="mgr-row" style="flex-wrap:wrap">
        <span class="mgr-id">#${item.id}</span>
        <span class="mgr-badge ${d.review_type||''}">${typeLabel}</span>
        <span class="mgr-title">${esc((item.title||'').substring(0,60))}</span>
        <span class="mgr-badge ${statusBadge}">${statusBadge}</span>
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
    const staleness = data.draft_staleness || {};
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
      staleness.reason ? `stale: ${staleness.reason}` : '',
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
      const sourceIcon = sourceCfg.icon || '📋';
      const sourceLabel = sourceCfg.label || 'Задача';
      const statusCfg = _mgrUserReqStatus(d.status);
      const statusBadge = statusCfg.badge_class || (isPending ? 'pending' : 'answered');
      const statusText = statusCfg.label || (isPending ? 'ожидает' : 'отвечен');
      const cardClass = statusCfg.card_class || (isPending ? 'ureq-pending' : 'ureq-answered');
      const questionText = d.question || item.title || '';
      const created = item.created ? new Date(item.created).toLocaleString('ru') : '';
      const createdIcon = _mgrUserReqMeta('created_icon', '📅');
      const conflict = d.person_conflict || {};
      const isPersonConflict = d.type === 'person_conflict' && conflict && typeof conflict === 'object';
      const isMvpSendApproval = d.source_type === 'mvp_runtime'
        && d.approval_action
        && d.approval_action.type === 'channel_send';
      const isInboundFollowup = d.draft_origin === 'inbound_followup'
        && d.inbound_followup
        && typeof d.inbound_followup === 'object';

      // Collapsed header
      let html = `<div class="ureq-card ${cardClass}${isExpanded ? ' ureq-expanded' : ''}" data-id="${item.id}">`;
      html += `<div class="ureq-header" onclick="userReqMgr.toggle(${item.id})">`;
      html += `<span class="ureq-id">#${item.id}</span>`;
      html += `<span class="mgr-badge ${d.source_type||''}">${sourceIcon} ${sourceLabel}</span>`;
      html += `<span class="ureq-question">${esc(questionText)}</span>`;
      html += `<span class="mgr-badge ${statusBadge}">${statusText}</span>`;
      html += `<span class="ureq-chevron">${isExpanded ? _mgrControlIcon('expand_expanded', '▾') : _mgrControlIcon('expand_collapsed', '▸')}</span>`;
      html += `</div>`;

      // Expanded body
      if (isExpanded) {
        html += `<div class="ureq-body">`;
        // Source info
        html += `<div class="ureq-meta">`;
        html += `<span>${sourceIcon} ${sourceLabel} #${d.source_id || '?'}</span>`;
        if (created) html += `<span>${esc(createdIcon)} ${created}</span>`;
        html += `</div>`;
        // Full question
        html += `<div class="ureq-section"><div class="ureq-label">${esc(_mgrUserReqLabel('question_from_koan', '❓ Вопрос от Koan:'))}</div>`;
        html += `<div class="ureq-text">${esc(questionText)}</div></div>`;
        // Context
        if (d.context) {
          html += `<div class="ureq-section"><div class="ureq-label">${esc(_mgrUserReqLabel('context', '📋 Контекст:'))}</div>`;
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
          html += `<div class="ureq-section"><div class="ureq-label">${esc(_mgrUserReqLabel('response', '✅ Ваш ответ:'))}</div>`;
          html += `<div class="ureq-text ureq-response">${esc(d.response)}</div></div>`;
        } else if (isPending) {
          html += `<div class="ureq-section"><div class="ureq-label">${esc(_mgrUserReqLabel('response_input', '✏️ Ваш ответ:'))}</div>`;
          html += `<textarea class="ureq-input" id="ureqInput${item.id}" placeholder="${esc(_mgrUserReqMessage('input_placeholder', 'Напишите ответ для Koan...'))}" rows="3"></textarea>`;
          html += `<div class="ureq-actions">`;
          if (isPersonConflict) {
            html += `<button class="ureq-btn ureq-btn-send" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'same')">${esc(_mgrUserReqDecisionLabel('same', 'Это один человек'))}</button>`;
            html += `<button class="ureq-btn ureq-btn-send" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'different')">${esc(_mgrUserReqDecisionLabel('different', 'Это разные'))}</button>`;
            html += `<button class="ureq-btn ureq-btn-skip" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'unknown')">${esc(_mgrUserReqDecisionLabel('unknown', 'Пометь как неизвестно'))}</button>`;
          } else if (isMvpSendApproval) {
            html += `<button class="ureq-btn ureq-btn-send" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'approve')">${esc(_mgrUserReqDecisionLabel('approve', isInboundFollowup ? 'Подтвердить ответ' : 'Подтвердить'))}</button>`;
            html += `<button class="ureq-btn" onclick="event.stopPropagation();userReqMgr.editMvpDraft(${item.id})">${esc(_mgrUserReqDecisionLabel('edit_draft', 'Изменить'))}</button>`;
            if (isInboundFollowup) {
              html += `<button class="ureq-btn" onclick="event.stopPropagation();userReqMgr.convertInboundCandidateToTask(${item.id})">${esc(_mgrUserReqDecisionLabel('convert_to_task', 'В задачу'))}</button>`;
              html += `<button class="ureq-btn ureq-btn-skip" onclick="event.stopPropagation();userReqMgr.ignoreInboundThread(${item.id})">${esc(_mgrUserReqDecisionLabel('ignore_thread', 'Игнорировать тред'))}</button>`;
            } else {
              html += `<button class="ureq-btn" onclick="event.stopPropagation();userReqMgr.refreshMvpDraftTarget(${item.id})">${esc(_mgrUserReqDecisionLabel('refresh_target', 'Обновить цель'))}</button>`;
            }
            html += `<button class="ureq-btn" onclick="event.stopPropagation();userReqMgr.openMvpDraftChannel(${item.id})">${esc(_mgrUserReqDecisionLabel('open_channel', 'Открыть канал'))}</button>`;
            html += `<button class="ureq-btn ureq-btn-skip" onclick="event.stopPropagation();userReqMgr.answerDecision(${item.id},'reject')">${esc(_mgrUserReqDecisionLabel('reject', 'Отклонить'))}</button>`;
          } else {
            html += `<button class="ureq-btn ureq-btn-skip" onclick="event.stopPropagation();userReqMgr.answer(${item.id},'skip')">${esc(_mgrUserReqAction('skip', '⏭ Пропустить'))}</button>`;
            html += `<button class="ureq-btn ureq-btn-send" onclick="event.stopPropagation();userReqMgr.answer(${item.id})">${esc(_mgrUserReqAction('send', '📨 Отправить'))}</button>`;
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
      return `<button class="btn" type="button" onclick="event.stopPropagation();entityMgr.openEntity('person_profile', ${personId})">person#${personId}</button>`;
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
      if (!match) return `<span class="mgr-badge normal">${esc(ref)}</span>`;
      return `<button class="btn" type="button" onclick="event.stopPropagation();entityMgr.openEntity('episode', ${Number(match[1])})">${esc(ref)}</button>`;
    }).join('');
    const fallbackPersonId = Number(conflict.person_id || data.source_id || 0);
    const fallbackPerson = fallbackPersonId ? `person#${fallbackPersonId}` : _mgrUserReqMessage('no_conflict_candidate', 'Нет person refs');
    return `
      <div class="ureq-section">
        <div class="ureq-label">${esc(_mgrUserReqLabel('candidates', '👥 Кандидаты:'))}</div>
        <div class="ureq-actions">${personButtons || `<span class="ureq-text">${esc(fallbackPerson)}</span>`}</div>
      </div>
      <div class="ureq-section">
        <div class="ureq-label">${esc(_mgrUserReqLabel('conflicting_identifiers', '🪪 Конфликтующие identifiers:'))}</div>
        ${identifierLines.length ? identifierLines.join('') : `<div class="ureq-text">${esc(_mgrUserReqMessage('no_conflicting_identifiers', 'Нет identifiers'))}</div>`}
      </div>
      <div class="ureq-section">
        <div class="ureq-label">${esc(_mgrUserReqLabel('conflicting_episodes', '🎞 Episodes:'))}</div>
        <div class="ureq-actions">${episodeButtons || `<span class="ureq-text">${esc(_mgrUserReqMessage('no_conflicting_episodes', 'Нет episode refs'))}</span>`}</div>
      </div>
    `;
  },
  updateBadge() {
    const badge = document.getElementById('userReqPendingBadge');
    const btn = document.querySelector('.sidebar-tabs button[data-tab="userrequests"]') || document.getElementById('tabBtnUserReq');
    if (this.pendingCount > 0) {
      badge.style.display = 'inline';
      badge.textContent = this.pendingCount;
      if (typeof setSidebarTabBadge === 'function') {
        setSidebarTabBadge('userrequests', this.pendingCount);
      } else if (btn) {
        btn.textContent = `❓${this.pendingCount}`;
      }
    } else {
      badge.style.display = 'none';
      if (typeof setSidebarTabBadge === 'function') {
        setSidebarTabBadge('userrequests', 0);
      } else if (btn) {
        btn.textContent = _mgrUserReqTabBadgeIcon('❓');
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
    badge.className = ['mgr-badge', kind].filter(Boolean).join(' ');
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
      badge.style.display = pendingCount ? 'inline' : 'none';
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
        <button class="btn" type="button" onclick="kernelMgr.openApproval(${Number(item.id || 0)})">Open</button>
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
          return `<option value="${t.type}">${t.icon||_mgrDefaultIcon('collection', '📦')} ${esc(t.title||t.type)}${cnt}${bi}</option>`;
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
    if (!typeId) { sub.style.display = 'none'; list.innerHTML = ''; return; }
    sub.style.display = 'flex';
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
      if (e.category) extra += `<span class="mgr-badge entity-cat">${esc(e.category)}</span>`;
      if (e.quality === 'important') extra += `<span class="mgr-badge important">${esc(_mgrEntityQualityIcon('important', '⭐'))}</span>`;
      if (e.status) extra += `<span class="mgr-badge ${e.status}">${esc(_mgrStatusText(e.status, 'code'))}</span>`;
      if (e.review_type) {
        const typeIcon = _mgrReviewTypeIcon(e.review_type, '');
        if (typeIcon) extra += `<span class="mgr-badge ${e.review_type}">${esc(typeIcon)}</span>`;
      }
      if (e.result) extra += `<span class="mgr-badge ${e.result}">${e.result}</span>`;
      if (e.priority && e.priority !== 'normal') extra += `<span class="mgr-badge ${e.priority}">${esc(_mgrPriorityText(e.priority, 'code'))}</span>`;
      // Date info
      const date = e.created_at ? `<span class="mgr-date">${e.created_at.substring(5, 16)}</span>` : '';
      return `<div class="mgr-row entity-row" onclick="entityMgr.showDetail(${e.id})" style="cursor:pointer">
        <span class="mgr-id">#${e.id}</span>
        <span class="mgr-title">${esc(e.title||_mgrUiText('entity.untitled', '(без названия)'))}</span>
        <span class="mgr-meta">${extra}${date}</span>
        <span class="mgr-actions">
          <button class="mgr-btn" onclick="event.stopPropagation();entityMgr.del(${e.id}, this)" title="${esc(_mgrActionLabel('delete_title', 'Удалить'))}">${esc(_mgrActionIcon('delete', '✕'))}</button>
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
      <button class="pag-btn" onclick="entityMgr.goPage(1)" ${this.page<=1?'disabled':''}>${_mgrControlIcon('pagination_first', '⇤')}</button>
      <button class="pag-btn" onclick="entityMgr.goPage(${this.page-1})" ${this.page<=1?'disabled':''}>${_mgrControlIcon('pagination_prev', '◂')}</button>
      <span class="pag-info">${esc(_mgrUiFmt('entity.pagination', '{from}–{to} из {filtered}{suffix}', {from: showingFrom, to: showingTo, filtered: this.filtered, suffix}))}</span>
      <button class="pag-btn" onclick="entityMgr.goPage(${this.page+1})" ${this.page>=totalPages?'disabled':''}>${_mgrControlIcon('pagination_next', '▸')}</button>
      <button class="pag-btn" onclick="entityMgr.goPage(${totalPages})" ${this.page>=totalPages?'disabled':''}>${_mgrControlIcon('pagination_last', '⇥')}</button>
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
    try {
      const r = await fetch(`/api/entities/${encodeURIComponent(this.currentType)}/${id}`);
      const d = await r.json();
      const entry = d.entry;
      if (!entry) return showToast(_mgrUiText('entity.not_found', 'Не найдено'), 'error');
      this._openDetailPanel(entry);
    } catch(e) { showToast(_mgrUiError(e.message), 'error'); }
  },
  _openDetailPanel(entry) {
    // Remove existing panel
    const old = document.getElementById('entityDetailPanel');
    if (old) old.remove();

    const panel = document.createElement('div');
    panel.id = 'entityDetailPanel';
    panel.className = 'entity-detail-panel';

    const dataStr = entry.data ? JSON.stringify(entry.data, null, 2) : '{}';
    const typeDef = this.types.find(t => t.type === this.currentType);
    const typeTitle = typeDef ? `${typeDef.icon||_mgrDefaultIcon('collection', '📦')} ${typeDef.title}` : this.currentType;
    const hasPersonHistory = this.currentType === 'person_profile';
    const personCardSection = hasPersonHistory ? `
          <div class="detail-section">
            <label>${esc(_mgrUiText('entity.detail.person_card_label', 'Person card'))}</label>
            <div id="_dp_person_card">${esc(_mgrCommonText('loading', 'Загрузка...'))}</div>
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
        <div class="detail-tabs">
          <button class="detail-tab active" data-detail-tab-btn="overview">${esc(_mgrUiText('entity.detail.overview_tab', 'Обзор'))}</button>
          <button class="detail-tab" data-detail-tab-btn="history">${esc(_mgrUiText('entity.detail.state_history_label', 'История status'))}</button>
        </div>
      ` : '';
    const personHistorySection = hasPersonHistory ? `
        <div class="detail-tab-panel detail-tab-hidden" data-detail-tab-panel="history">
          <div class="detail-section detail-history-section">
            <label>${esc(_mgrUiText('entity.detail.state_history_label', 'История status'))}</label>
            <div class="detail-history-list" id="_dp_history_list">${esc(_mgrUiText('entity.detail.state_history_loading', 'Загрузка…'))}</div>
          </div>
        </div>
      ` : '';

    panel.innerHTML = `
      <div class="detail-header">
        <span class="detail-type">${typeTitle}</span>
        <span class="detail-id">#${entry.id}</span>
        <button class="detail-close" onclick="document.getElementById('entityDetailPanel').remove()">${esc(_mgrCommonText('close_icon', '✕'))}</button>
      </div>
      <div class="detail-body">
        ${detailTabs}
        <div class="detail-tab-panel" data-detail-tab-panel="overview">
          <div class="detail-section">
            <label>${esc(_mgrCommonText('title_label', 'Название'))}</label>
            <input id="_dp_title" value="${esc(entry.title||'')}">
          </div>
          <div class="detail-section">
            <label>${esc(_mgrCommonText('description_label', 'Описание'))}</label>
            <textarea id="_dp_desc" rows="4">${esc(entry.description||'')}</textarea>
          </div>
          ${personCardSection}
          ${dataFields ? `<div class="detail-section"><label>${esc(_mgrUiText('entity.detail.data_label', 'Данные'))}</label>${dataFields}</div>` : ''}
          <div class="detail-section detail-json-section">
            <label onclick="this.nextElementSibling.classList.toggle('collapsed')">${esc(_mgrUiText('entity.detail.json_label', 'JSON ▾'))}</label>
            <textarea id="_dp_json" class="detail-json collapsed" rows="8">${esc(dataStr)}</textarea>
          </div>
          <div class="detail-dates">
            ${esc(_mgrUiFmt('entity.detail.created_updated', 'создано: {created} · обновлено: {updated}', {created: entry.created_at || '?', updated: entry.updated_at || '?'}))}
          </div>
        </div>
        ${personHistorySection}
      </div>
      <div class="detail-actions">
        <button class="btn" onclick="document.getElementById('entityDetailPanel').remove()">${esc(_mgrCommonText('close', 'Закрыть'))}</button>
        <button class="btn danger" onclick="entityMgr._detailDelete(${entry.id})">${esc(_mgrCommonText('delete', 'Удалить'))}</button>
        <button class="btn primary" id="_dp_save">${esc(_mgrCommonText('save', 'Сохранить'))}</button>
      </div>
    `;

    document.body.appendChild(panel);
    if (hasPersonHistory) {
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
      let data = {};
      try { data = JSON.parse(panel.querySelector('#_dp_json').value); } catch(e) { return showToast(_mgrUiText('entity.detail.invalid_json', 'Невалидный JSON'), 'error'); }
      const saveBtn = panel.querySelector('#_dp_save');
      saveBtn.classList.add('btn-processing');
      try {
        await fetch(`/api/entities/${encodeURIComponent(this.currentType)}/update`, {
          method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({id: entry.id, title: panel.querySelector('#_dp_title').value, description: panel.querySelector('#_dp_desc').value, data})
        });
        panel.remove();
        this.loadEntries();
        showToast(_mgrUiText('entity.detail.saved', 'Сохранено'), 'success');
      } finally { saveBtn.classList.remove('btn-processing'); }
    };
  },
  _setDetailTab(panel, tabName) {
    panel.querySelectorAll('[data-detail-tab-btn]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.detailTabBtn === tabName);
    });
    panel.querySelectorAll('[data-detail-tab-panel]').forEach((section) => {
      section.classList.toggle('detail-tab-hidden', section.dataset.detailTabPanel !== tabName);
    });
  },
  async _loadPersonStateHistory(id, panel, entry) {
    const container = panel.querySelector('#_dp_history_list');
    if (!container) return;
    let history = Array.isArray(entry?.data?.state_history) ? entry.data.state_history : [];
    try {
      const r = await fetch(`/api/person/${id}/state_history`);
      if (r.ok) {
        const d = await r.json();
        if (Array.isArray(d.state_history)) history = d.state_history;
      }
    } catch (_) {}
    container.innerHTML = this._renderStateHistory(history);
  },
  _renderStateHistory(history) {
    if (!Array.isArray(history) || history.length === 0) {
      return `<div class="detail-history-empty">${esc(_mgrUiText('entity.detail.state_history_empty', 'Переходов пока нет'))}</div>`;
    }
    return history.map((item) => {
      const action = String(item?.action || 'unknown');
      const reason = String(item?.reason || '');
      const refs = Array.isArray(item?.source_refs) ? item.source_refs : [];
      return `<div class="detail-history-item">
        <div class="detail-history-action">${esc(action)}</div>
        ${reason ? `<div class="detail-history-reason">${esc(reason)}</div>` : ''}
        ${refs.length ? `<div class="detail-history-refs">${esc(refs.join(' · '))}</div>` : ''}
      </div>`;
    }).join('');
  },
  async _detailDelete(id) {
    const confirmed = await showAppConfirm(
      _mgrUiFmt('entity.detail.delete_confirm', 'Удалить запись #{id}?', {id}),
      {
        title: _mgrCommonText('delete', 'Удалить'),
        confirmLabel: _mgrCommonText('delete', 'Удалить'),
        cancelLabel: _mgrCommonText('cancel', 'Отмена'),
      },
    );
    if (!confirmed) return;
    try {
      await fetch(`/api/entities/${encodeURIComponent(this.currentType)}/delete`, {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id})
      });
      document.getElementById('entityDetailPanel')?.remove();
      this.loadEntries();
      showToast(_mgrUiFmt('entity.detail.deleted', 'Удалено #{id}', {id}), 'success');
    } catch(e) { showToast(_mgrUiError(e), 'error'); }
  },
  async _loadPersonCard(id, panel, entry) {
    const container = panel.querySelector('#_dp_person_card');
    if (!container) return;
    try {
      const r = await fetch(`/api/person/${id}`);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      container.innerHTML = this._renderPersonCard(d, entry);
    } catch (e) {
      container.innerHTML = `<div class="detail-history-empty">${esc(_mgrUiError(e.message || e))}</div>`;
    }
  },
  _renderPersonCard(detail, entry) {
    const profile = detail?.profile || entry?.data || {};
    const episodes = Array.isArray(detail?.episodes) ? detail.episodes : [];
    const identifiers = Array.isArray(detail?.identifiers) ? detail.identifiers : [];
    const explain = detail?.explain || {};
    const actions = Array.isArray(detail?.actions) ? detail.actions : [];
    const personId = Number(detail?.person_id || profile.person_id || entry?.id || 0);
    const summaryMedium = detail?.summary_medium || profile.summary_medium || '';
    const summaryShort = profile.summary_short || '';
    const actionHtml = actions.length
      ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">${actions.map((action) => (
          action.locked
            ? `<button class="btn" type="button" disabled title="locked">🔒 ${esc(action.label || action.id || 'action')}</button>`
            : `<button class="btn" type="button" onclick="entityMgr.runPersonAction(${personId}, ${JSON.stringify(String(action.id || ''))})">${esc(action.label || action.id || 'action')}</button>`
        )).join('')}</div>`
      : '';
    const identifierHtml = identifiers.length
      ? identifiers.map((item) => `<div class="detail-history-item"><div class="detail-history-action">${esc(item.identifier_type || 'id')}</div><div class="detail-history-reason">${esc(item.value_redacted || '')}</div></div>`).join('')
      : `<div class="detail-history-empty">${esc(_mgrUiText('entity.detail.identifiers_empty', 'Нет identifiers'))}</div>`;
    const episodeHtml = episodes.length
      ? episodes.slice(0, 8).map((item) => {
          const episodeId = Number(item.episode_id || 0);
          const openAction = episodeId ? `onclick="entityMgr.openEntity('episode', ${episodeId})"` : '';
          return `<div class="detail-history-item" ${openAction} style="cursor:${episodeId ? 'pointer' : 'default'}">
            <div class="detail-history-action">${esc(item.summary || item.title || `episode#${item.episode_id}`)}</div>
            <div class="detail-history-reason">${esc(`${item.role_in_episode || 'participant'} · ${(item.relevance_score || 0).toFixed(2)}`)}</div>
          </div>`;
        }).join('')
      : `<div class="detail-history-empty">${esc(_mgrUiText('entity.detail.episodes_empty', 'Нет episodes'))}</div>`;
    const explainFamilies = Array.isArray(explain?.confidence_breakdown?.families)
      ? explain.confidence_breakdown.families.map((item) => `${item.family}=${Number(item.score || 0).toFixed(2)}`).join(' · ')
      : '';
    return `
      ${summaryShort ? `<div class="task-desc"><strong>${esc(summaryShort)}</strong></div>` : ''}
      ${summaryMedium ? `<div class="task-desc">${esc(summaryMedium)}</div>` : ''}
      <div class="detail-fields">
        <div class="detail-field"><span class="detail-field-key">status</span><span class="detail-field-val">${esc(profile.status || '')}</span></div>
        <div class="detail-field"><span class="detail-field-key">importance</span><span class="detail-field-val">${esc(String(profile.importance_score ?? ''))}</span></div>
        <div class="detail-field"><span class="detail-field-key">identity</span><span class="detail-field-val">${esc(String(profile.identity_confidence ?? ''))}</span></div>
        <div class="detail-field"><span class="detail-field-key">area</span><span class="detail-field-val">${esc(profile.primary_area || '')}</span></div>
      </div>
      <div class="detail-section"><label>${esc(_mgrUiText('entity.detail.identifiers_label', 'Identifiers'))}</label>${identifierHtml}</div>
      <div class="detail-section"><label>${esc(_mgrUiText('entity.detail.episodes_label', 'Recent episodes'))}</label>${episodeHtml}</div>
      <div class="detail-section"><label>${esc(_mgrUiText('entity.detail.explain_label', 'Explain'))}</label>
        <div class="task-desc">${esc(explain.explanation || '')}</div>
        ${explainFamilies ? `<div class="task-desc">${esc(explainFamilies)}</div>` : ''}
      </div>
      ${actionHtml}
    `;
  },
  async runPersonAction(personId, actionId) {
    if (!personId || !actionId) return;
    if (actionId === 'forget') {
      try {
        const previewRes = await fetch(`/api/person/${personId}/forget_preview`);
        const preview = await previewRes.json();
        if (!previewRes.ok || !preview.success) throw new Error(preview.error || `HTTP ${previewRes.status}`);
        const confirmed = await showAppConfirm(
          preview.summary || `Forget person#${personId}?`,
          {
            title: _mgrUiText('entity.person.forget_title', 'Forget Person'),
            confirmLabel: _mgrUiText('entity.person.forget_confirm', 'Forget'),
            cancelLabel: _mgrCommonText('cancel', 'Отмена'),
          },
        );
        if (!confirmed) return;
        const actionRes = await fetch(`/api/person/${personId}/action`, {
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({action:'forget'})
        });
        const payload = await actionRes.json();
        if (!actionRes.ok || !payload.success) throw new Error(payload.error || `HTTP ${actionRes.status}`);
        document.getElementById('entityDetailPanel')?.remove();
        await this.loadEntries();
        showToast(payload.summary || `Forgot person#${personId}`, 'success');
      } catch (e) {
        showToast(_mgrUiError(e.message || e), 'error');
      }
      return;
    }
    if (actionId === 'blacklist_conversations' || actionId === 'unblacklist_conversations') {
      try {
        const actionRes = await fetch(`/api/person/${personId}/action`, {
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({action: actionId})
        });
        const payload = await actionRes.json();
        if (!actionRes.ok || !payload.success) throw new Error(payload.error || `HTTP ${actionRes.status}`);
        await this.openEntity('person_profile', personId);
        showToast(
          payload.conversation_blacklisted ? 'Conversation details blacklisted' : 'Conversation details restored',
          'success',
        );
      } catch (e) {
        showToast(_mgrUiError(e.message || e), 'error');
      }
    }
  },
  // Open entity detail from anywhere (chat, feed, etc.)
  async openEntity(typeId, entryId) {
    this.currentType = typeId;
    try {
      const r = await fetch(`/api/entities/${encodeURIComponent(typeId)}/${entryId}`);
      const d = await r.json();
      if (d.entry) this._openDetailPanel(d.entry);
      else showToast(_mgrUiText('entity.not_found', 'Не найдено'), 'error');
    } catch(e) { showToast(_mgrUiError(e.message), 'error'); }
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
      <label>${esc(_mgrUiText('entity.create.data_label', 'Данные (JSON)'))}</label><textarea id="_ej" rows="10" style="font-family:monospace;font-size:12px">${esc(templateJson)}</textarea>
      <div class="modal-actions">
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${esc(_mgrCommonText('cancel', 'Отмена'))}</button>
        <button class="btn primary" id="_esave">${esc(_mgrCommonText('create', 'Создать'))}</button>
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
      if (!r.ok) { const d = await r.json().catch(()=>({})); showToast(_mgrUiError(d.error || r.status), 'error'); return; }
      await this.loadEntries();
      showToast(_mgrUiFmt('entity.detail.deleted', 'Удалено #{id}', {id}), 'success');
    } catch(e) { showToast(_mgrUiError(e), 'error'); }
  }
};

if (typeof window !== 'undefined') {
  Object.assign(window, {stackMgr, taskMgr, reviewMgr, userReqMgr, kernelMgr, entityMgr});
}
