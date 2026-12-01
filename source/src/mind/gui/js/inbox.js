function _inboxLocale() {
  return typeof getActiveUiLocale === 'function' ? getActiveUiLocale() : 'ru';
}

function _inboxT(key, fallback, vars) {
  const locale = _inboxLocale();
  const catalog = typeof getUiSidebarConfig === 'function' ? getUiSidebarConfig()?.inbox : null;
  const bag = catalog && Object.hasOwn(catalog, key) ? catalog[key] : null;
  let text = (bag && (bag[locale] || bag.ru || bag.en)) || fallback || key;
  if (vars && typeof text === 'string') {
    for (const [name, value] of Object.entries(vars)) {
      text = text.replace(`{${name}}`, String(value));
    }
  }
  return text;
}

const inboxMgr = {
  cards: [],
  counts: { active: 0, history: 0, pending: 0 },
  filter: 'waiting',

  _validFeed(data) {
    if (!data || !Array.isArray(data.cards) || !data.counts) return false;
    if (!['active', 'history', 'pending'].every(key =>
      Number.isSafeInteger(data.counts[key]) && data.counts[key] >= 0)) return false;
    const ids = new Set();
    return data.cards.every(card => {
      if (!card || typeof card !== 'object') return false;
      if (!['string', 'number'].includes(typeof card.request_id)) return false;
      const id = Number(card.request_id);
      if (!Number.isSafeInteger(id) || id <= 0 || ids.has(id)) return false;
      ids.add(id);
      return typeof card.kind === 'string' && !!card.kind &&
        ['active', 'history'].includes(card.filter) && Array.isArray(card.actions) &&
        card.actions.every(action => typeof action === 'string' && /^[a-z][a-z0-9_]*$/.test(action)) &&
        (!Array.isArray(card.diagnostic_chips) || card.diagnostic_chips.every(chip =>
          chip && typeof chip === 'object'));
    });
  },

  async load() {
    const epoch = this._loadEpoch = (this._loadEpoch || 0) + 1;
    this._loadState = 'loading';
    this.render();
    try {
      const response = await fetch('/api/inbox/feed');
      if (!response.ok) throw new Error('inbox-http-error');
      const data = await response.json();
      if (epoch !== this._loadEpoch) return;
      if (!this._validFeed(data)) throw new Error('inbox-shape-error');
      this._rememberInputs();
      this.cards = data.cards;
      this.counts = data.counts;
      this._hasFeed = true;
      this._loadState = 'ready';
      this._pruneInputs();
      this.render(false);
      this.updateBadge();
    } catch (error) {
      if (epoch !== this._loadEpoch) return;
      this._loadState = 'error';
      this.render();
    }
  },

  _rememberInputs() {
    if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return;
    if (!this._localInputs) this._localInputs = new Map();
    document.querySelectorAll('#inboxMgrList textarea, #inboxMgrList input, #inboxMgrList select').forEach(input => {
      if (!input.id) return;
      const id = Number(input.closest('.inbox-card')?.dataset.requestId || 0);
      const card = this.cards.find(item => Number(item.request_id) === id);
      if (input.classList.contains('inbox-draft-input') && input.value === String(card?.draft_preview || '')) {
        this._localInputs.delete(input.id);
      } else {
        this._localInputs.set(input.id, { value: input.value, requestId: id });
      }
    });
  },

  _pruneInputs() {
    for (const id of this._editingDrafts || []) {
      if (!this.cards.some(card => Number(card.request_id) === id && this._canEditDraft(card))) {
        this._editingDrafts.delete(id);
        this._localInputs?.delete('inboxDraft' + id);
      }
    }
    for (const id of this._expandedDrafts || []) {
      if (!this.cards.some(card => Number(card.request_id) === id)) this._expandedDrafts.delete(id);
    }
    for (const [key, local] of this._localInputs || []) {
      const card = this.cards.find(item => Number(item.request_id) === local.requestId);
      if (local.requestId && !card) this._localInputs.delete(key);
      else if (key.startsWith('inboxDraft') && (!card.actions.some(action =>
        ['edit', 'approve', 'reject'].includes(action)) || local.value === String(card.draft_preview || ''))) {
        this._localInputs.delete(key);
      }
    }
  },

  _fillList(list, html, focus) {
    list.innerHTML = html;
    list.setAttribute?.('aria-busy', String(this._loadState === 'loading'));
    for (const [key, local] of this._localInputs || []) {
      const input = document.getElementById(key);
      if (input) input.value = local.value;
    }
    const input = focus && document.getElementById(focus.id);
    if (input) {
      input.focus({ preventScroll: true });
      if (focus.start !== null && typeof input.setSelectionRange === 'function') {
        input.setSelectionRange(focus.start, focus.end);
      }
    }
    this._syncDraftPreviews(list);
    if (!this._previewObserver && typeof ResizeObserver !== 'undefined') {
      this._previewObserver = new ResizeObserver(() => this._syncDraftPreviews(list));
      this._previewObserver.observe(list);
    }
  },

  _syncDraftPreviews(list) {
    for (const preview of list.querySelectorAll?.('.inbox-draft-preview') || []) {
      if (!preview.getBoundingClientRect().width) continue;
      const id = Number(preview.dataset.requestId);
      const expanded = !!this._expandedDrafts?.has(id);
      const long = preview.scrollHeight > 104;
      const button = document.getElementById('inboxPreviewToggle' + id);
      preview.classList.toggle('is-collapsed', long && !expanded);
      if (button) {
        button.hidden = !long;
        button.setAttribute('aria-expanded', String(expanded));
        button.textContent = expanded ? _inboxT('collapse_draft', 'Свернуть') : _inboxT('expand_draft', 'Показать всё');
      }
    }
  },

  toggleDraftPreview(id) {
    if (!this._expandedDrafts) this._expandedDrafts = new Set();
    if (this._expandedDrafts.has(id)) this._expandedDrafts.delete(id);
    else this._expandedDrafts.add(id);
    const list = document.getElementById('inboxMgrList');
    if (list) this._syncDraftPreviews(list);
  },

  _draftPreview(card) {
    if (!card.draft_preview) return '';
    const id = Number(card.request_id);
    return `<div class="inbox-quote-group"><div class="inbox-text inbox-draft-preview is-collapsed" id="inboxPreview${id}" data-request-id="${id}">${esc(card.draft_preview)}</div><button class="btn inbox-preview-toggle" id="inboxPreviewToggle${id}" type="button" aria-expanded="false" aria-controls="inboxPreview${id}" onclick="inboxMgr.toggleDraftPreview(${id})" hidden>${esc(_inboxT('expand_draft', 'Показать всё'))}</button></div>`;
  },

  _filteredCards(filter = this.filter) {
    if (filter === 'all') return this.cards;
    const statuses = filter === 'sent' ? ['sent', 'verified']
      : ['waiting', 'failed', 'pending', 'waiting_approval', 'send_failed', 'refresh_required', 'stale', 'auth_required'];
    return this.cards.filter(card => statuses.includes(card.status_chip));
  },

  _chip(label, extraClass = '') {
    if (!label) return '';
    return `<span class="inbox-chip ${extraClass}">${esc(label)}</span>`;
  },

  _statusChip(status) {
    const token = String(status || '').trim();
    return this._chip(_inboxT('status_' + (token || 'pending'), token || 'pending'),
      'status-' + esc(token || 'pending'));
  },

  _diagnostics(card) {
    const diagnostics = card.diagnostics || {};
    const fallback = [];
    if (diagnostics.contour) fallback.push({ key: 'contour', label: 'contour', value: diagnostics.contour });
    if (diagnostics.model_profile) fallback.push({ key: 'model_profile', label: 'model', value: diagnostics.model_profile });
    if (diagnostics.tool_called) fallback.push({ key: 'tool_called', label: 'tool', value: diagnostics.tool_called });
    if (diagnostics.escalation_used) fallback.push({ key: 'escalation_used', label: 'escalation', value: 'used', tone: 'warn' });
    const chips = Array.isArray(card.diagnostic_chips) && card.diagnostic_chips.length ? card.diagnostic_chips : fallback;
    if (!chips.length) return '';
    const rendered = chips.map((chip) => {
      const key = String(chip.key || 'field').replace(/[^a-z0-9_-]/gi, '_').toLowerCase();
      const tone = chip.tone === 'warn' ? ' warn' : '';
      return `<span class="inbox-chip inbox-diagnostic-chip diagnostic-${esc(key)}${tone}"><span class="inbox-chip-label">${esc(chip.label || key)}</span><span>${esc(chip.value || '')}</span></span>`;
    }).join('');
    return `<details class="inbox-diagnostics"><summary>${esc(_inboxT('diagnostics_summary', 'Подробности'))}</summary><div class="inbox-diagnostics-row">${rendered}</div></details>`;
  },

  _actions(card) {
    const editing = this._editingDrafts?.has(Number(card.request_id));
    const serverActions = Array.isArray(card.actions) ? card.actions : [];
    const available = this._canEditDraft(card) && !serverActions.includes('edit')
      ? [...serverActions, 'edit'] : serverActions;
    const actions = available.flatMap(action => action === 'edit' && editing
      ? [...(serverActions.includes('edit') ? ['save_edit'] : []), 'cancel_edit'] : [action]);
    if (!actions.length) return '';
    const cardLabels = card.action_labels && typeof card.action_labels === 'object' ? card.action_labels : {};
    const busy = this._isBusy(card.request_id);
    return actions.map((action) => {
      const cls = action === 'approve' ? 'btn btn-primary' : (action === 'reject' || action === 'ignore_thread' ? 'btn' : 'btn');
      const labels = {
        approve: _inboxT('approve', 'Одобрить отправку'),
        edit: _inboxT('edit', 'Изменить'),
        save_edit: _inboxT('save_edit', 'Сохранить правку'),
        cancel_edit: _inboxT('cancel_edit', 'Отменить правку'),
        reject: _inboxT('reject', 'Отклонить'),
        refresh: _inboxT('refresh', 'Обновить'),
        open_channel: _inboxT('open_channel', 'Открыть канал'),
        convert_to_task: _inboxT('convert_to_task', 'Сделать задачей'),
        ignore_thread: _inboxT('ignore_thread', 'Игнорировать')
      };
      const label = Object.hasOwn(labels, action) ? labels[action] : (cardLabels[action] || action);
      const known = Object.hasOwn(labels, action);
      const busyAttr = !known || (busy && action !== 'open_channel') ? ' disabled' : '';
      const handler = known ? ` onclick="inboxMgr.runAction(${Number(card.request_id || 0)}, '${action}')"` : '';
      const control = action === 'edit' ? ` id="inboxEdit${Number(card.request_id)}" aria-controls="inboxDraft${Number(card.request_id)}" aria-expanded="false"` : '';
      return `<button class="${cls}${busy && busyAttr ? ' btn-processing' : ''}" type="button"${control}${busyAttr}${handler}>${esc(label)}</button>`;
    }).join('');
  },

  _draftInput(card) {
    const actions = Array.isArray(card.actions) ? card.actions : [];
    if (!actions.includes('edit') && !actions.includes('approve') && !actions.includes('reject')) return '';
    if (this._SEND_TEXT_KINDS.includes(card.kind) && !this._editingDrafts?.has(Number(card.request_id))) return '';
    const value = esc(card.draft_preview || '');
    return `<textarea class="inbox-draft-input" id="inboxDraft${Number(card.request_id || 0)}" aria-label="${esc(_inboxT('draft_label', 'Текст черновика'))}" placeholder="${esc(_inboxT('draft_placeholder', 'Черновик или причина'))}">${value}</textarea>`;
  },

  _canEditDraft(card) {
    return !!card && this._SEND_TEXT_KINDS.includes(card.kind) &&
      card.actions?.some(action => action === 'edit' || action === 'approve');
  },

  _editDraft(id, cancel = false) {
    const key = Number(id);
    const card = this.cards.find(item => Number(item.request_id) === key);
    if (!this._canEditDraft(card) || this._isBusy(key)) return;
    this._rememberInputs();
    if (!this._editingDrafts) this._editingDrafts = new Set();
    if (cancel) {
      this._editingDrafts.delete(key);
      this._localInputs?.delete('inboxDraft' + key);
    } else this._editingDrafts.add(key);
    this.render(false);
    document.getElementById((cancel ? 'inboxEdit' : 'inboxDraft') + key)?.focus({ preventScroll: true });
  },

  _feedbackKind(card, verdict = '') {
    const status = String(card.status_raw || card.status_chip || '').toLowerCase();
    if (card.kind === 'channel_auth_recovery') return 'recovery_used';
    if (card.kind === 'inbound_followup') return 'follow_up_handled';
    if (status.includes('failed') || status.includes('failure')) return 'send_failed';
    if (status.includes('rejected')) return 'draft_rejected';
    if (status.includes('sent') || status.includes('verified') || status.includes('approved')) return 'draft_approved';
    if (card.kind === 'send_draft' && verdict === 'up') return 'draft_approved';
    if (card.kind === 'send_draft' && verdict === 'down') return 'draft_rejected';
    return 'free_text';
  },

  _feedbackSurface(card) {
    const explicit = String(card.feedback_surface || '').trim();
    if (explicit) return explicit;
    const status = String(card.status_raw || card.status_chip || '').toLowerCase();
    if (card.kind === 'channel_auth_recovery') return 'recovery_dialog';
    if (card.kind === 'inbound_followup') return 'follow_up_candidate';
    if (status.includes('failed') || status.includes('failure')) return 'send_failure_dialog';
    return 'inbox_card';
  },

  _feedbackKey(card, surface = '') {
    const id = Number(card.request_id || 0);
    const token = String(surface || this._feedbackSurface(card) || 'inbox_card').replace(/[^a-z0-9_-]/gi, '_');
    return `${token}_${id}`;
  },

  _failureKindOptions() {
    return [
      ['', _inboxT('failure_kind', 'Тип ошибки')],
      ['wrong_tool_selected', _inboxT('wrong_tool_selected', 'Неверный инструмент')],
      ['missed_evidence', _inboxT('missed_evidence', 'Не учтены данные')],
      ['answered_when_should_have_drafted', _inboxT('answered_when_should_have_drafted', 'Нужен был черновик')],
      ['drafted_when_should_have_answered', _inboxT('drafted_when_should_have_answered', 'Нужен был ответ')],
      ['bad_packet_summary', _inboxT('bad_packet_summary', 'Неточная сводка')],
      ['leaked_secret', _inboxT('leaked_secret', 'Раскрыт секрет')],
    ];
  },

  _feedbackContext(card, failureKind = '') {
    const source = card.feedback_context && typeof card.feedback_context === 'object' ? card.feedback_context : {};
    const normalized = {
      originating_contour: String(source.originating_contour || source.contour || card.originating_contour || card.contour || ''),
      model_profile: String(source.model_profile || card.model_profile || ''),
      scenario_id: String(source.scenario_id || card.scenario_id || ''),
      tool_called: String(source.tool_called || card.tool_called || ''),
      escalation_used: !!(source.escalation_used || card.escalation_used),
      failure_kind: String(failureKind || source.failure_kind || card.failure_kind || ''),
    };
    return normalized;
  },

  _feedbackFailureKind(id, surface = '') {
    if (typeof document === 'undefined') return '';
    const card = this.cards.find((item) => Number(item.request_id || 0) === Number(id || 0)) || { request_id: Number(id || 0), kind: 'free_text' };
    const key = this._feedbackKey(card, surface || this._feedbackSurface(card));
    const input = document.getElementById('inboxFailureKind' + key);
    return input ? input.value.trim() : '';
  },

  _feedbackPayload(card, verdict, comment = '', surfaceOverride = '') {
    const id = Number(card.request_id || 0);
    const surface = surfaceOverride || this._feedbackSurface(card);
    const failureKind = this._feedbackFailureKind(id, surface);
    const feedbackContext = this._feedbackContext(card, failureKind);
    return {
      kind: this._feedbackKind(card, verdict),
      verdict,
      surface,
      comment,
      context_ref: id ? `user_requests#${id}` : '',
      ...feedbackContext,
      feedback_context: feedbackContext,
    };
  },

  _feedbackControls(card, options = {}) {
    const id = Number(card.request_id || 0);
    const surface = options.surface || this._feedbackSurface(card);
    const key = this._feedbackKey(card, surface);
    const extraClass = options.footer ? ' inbox-feedback-footer' : '';
    const submitLabel = options.submitLabel || _inboxT('send', 'Отправить');
    const optionHtml = this._failureKindOptions().map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join('');
    return `<div class="inbox-feedback${extraClass}" data-feedback-for="${id}" data-feedback-surface="${esc(surface)}">
      <button class="inbox-feedback-btn" type="button" title="${esc(_inboxT('good_result', 'Хороший результат'))}" onclick="inboxMgr.sendFeedback(${id}, 'up', '${esc(surface)}')">👍</button>
      <button class="inbox-feedback-btn" type="button" title="${esc(_inboxT('bad_result', 'Плохой результат'))}" onclick="inboxMgr.sendFeedback(${id}, 'down', '${esc(surface)}')">👎</button>
      <select class="inbox-feedback-kind" id="inboxFailureKind${esc(key)}" title="${esc(_inboxT('failure_kind', 'Тип ошибки'))}">${optionHtml}</select>
      <input class="inbox-feedback-input" id="inboxFeedback${esc(key)}" type="text" maxlength="500" placeholder="${esc(_inboxT('comment_placeholder', 'Комментарий'))}" onkeydown="inboxMgr.onFeedbackKey(event, ${id}, '${esc(surface)}')">
      <button class="inbox-feedback-submit" type="button" onclick="inboxMgr.sendFeedback(${id}, 'neutral', '${esc(surface)}')">${esc(submitLabel)}</button>
    </div>`;
  },

  _footerFeedbackControls() {
    return this._feedbackControls({ request_id: 0, kind: 'free_text', feedback_context: {} }, {
      surface: 'free_text_footer',
      footer: true,
      submitLabel: _inboxT('send_feedback', 'Отправить отзыв'),
    });
  },

  render(preserveInputs = true) {
    if (preserveInputs) this._rememberInputs();
    const focused = document.activeElement;
    const focus = focused?.id && document.getElementById('inboxMgrList')?.contains?.(focused)
      ? { id: focused.id, start: focused.selectionStart, end: focused.selectionEnd } : null;
    const bar = document.getElementById('inboxFilterBar');
    if (bar) {
      const focusedFilter = bar.contains?.(focused) ? focused?.dataset?.filter : null;
      const pending = Number(this.counts.pending || 0);
      const unknown = this._loadState && !this._hasFeed && !this.cards.length;
      const filters = [
        { id: 'waiting', label: _inboxT('filter_waiting', 'Ждёт меня'), count: pending },
        { id: 'sent', label: _inboxT('filter_sent', 'Отправлено'), count: this._filteredCards('sent').length },
        { id: 'all', label: _inboxT('filter_all', 'Всё'), count: this.cards.length },
      ];
      bar.innerHTML = filters.map((filter) => (
        `<button class="inbox-filter-btn${this.filter === filter.id ? ' active' : ''}" data-filter="${filter.id}" aria-pressed="${this.filter === filter.id}" type="button" onclick="inboxMgr.setFilter('${filter.id}')">${esc(filter.label)}${unknown ? '' : ` ${filter.count}`}</button>`
      )).join('');
      if (focusedFilter) bar.querySelector(`[data-filter="${focusedFilter}"]`)?.focus({ preventScroll: true });
    }

    const list = document.getElementById('inboxMgrList');
    if (!list) return;
    const notice = this._loadState === 'error'
      ? `<div class="inbox-load-error" role="alert"><p>${esc(_inboxT('load_error', 'Не удалось загрузить входящие.'))}</p>${this.cards.length ? `<p>${esc(_inboxT('cached_data', 'Показаны ранее загруженные данные.'))}</p>` : ''}<button class="btn" type="button" onclick="inboxMgr.load()">${esc(_inboxT('retry', 'Повторить'))}</button></div>`
      : '';
    const cards = this._filteredCards();
    if (!cards.length) {
      const empty = !this.cards.length && this._loadState === 'loading'
        ? `<div class="mgr-loading" role="status">${esc(_inboxT('loading', 'Загрузка…'))}</div>`
        : this._loadState === 'error' ? ''
          : `<div class="inbox-empty" role="status">${esc(this.filter === 'sent'
            ? _inboxT('empty_sent', 'Пока ничего не отправлено.') : this.filter === 'all'
              ? _inboxT('empty_all', 'Запросов пока нет.') : _inboxT('empty_active', 'Ничего не ждёт вас.'))}</div>`;
      this._fillList(list, `${notice}${empty}${this._footerFeedbackControls()}`, focus);
      return;
    }
    const cardHtml = cards.map((card) => {
      const meta = [
        card.account_identity ? this._chip(card.account_identity) : '',
        card.risk_chip ? this._chip(_inboxT('risk_' + card.risk_chip, card.risk_chip)) : '',
        this._statusChip(card.status_chip),
        card.next_action ? this._chip(card.next_action) : '',
      ].filter(Boolean).join('');
      const reason = card.reason_summary ? `<div class="inbox-reason"><div class="inbox-reason-label">${esc(_inboxT('reason_label', 'Почему предлагаю'))}</div><div class="inbox-text">${esc(card.reason_summary)}</div></div>` : '';
      const closed = ['rejected', 'ignored', 'cancelled', 'converted', 'completed'].includes(card.status_chip);
      const delivery = card.delivery_summary ? `<div class="inbox-text">${closed ? esc(_inboxT('previous_delivery', 'Предыдущая попытка')) + ': ' : ''}${esc(_inboxT('status_' + card.delivery_summary, card.delivery_summary))}</div>` : '';
      const failure = card.delivery_details?.failure_reason || card.delivery_details?.error || '';
      const failureText = failure ? `<div class="inbox-text inbox-delivery-error"><span>${esc(_inboxT('last_delivery_error', 'Последняя ошибка отправки'))}: </span>${esc(failure)}</div>` : '';
      // Q-091 (б), T-2381: пометка, а не запрет — «Принять» всё равно отправляет.
      const repeat = card.repeat_of_sent && card.repeat_of_sent.sent_time
        ? `<div class="inbox-text inbox-repeat-sent">${esc(_inboxT('repeat_sent', 'Такой текст уже ушёл {target} сегодня в {time}', { target: card.repeat_of_sent.target_label || card.target_label || '', time: card.repeat_of_sent.sent_time }))}</div>`
        : '';
      const question = card.question ? `<div class="inbox-card-title">${esc(card.question)}</div>` : `<div class="inbox-card-title">${esc(card.target_label || _inboxT('generic_item', 'Запрос'))}</div>`;
      const awaiting = this._SEND_TEXT_KINDS.includes(card.kind) && (card.actions || []).includes('approve');
      const target = card.target_label ? `<div class="inbox-target"><span class="inbox-target-label">${esc(_inboxT('target_label', 'Кому'))}</span><span class="inbox-target-avatar" aria-hidden="true">${esc(Array.from(String(card.target_label).trim())[0] || '')}</span><span class="inbox-target-name">${esc(card.target_label)}</span></div>` : '';
      const note = awaiting ? `<p class="inbox-confirmation-note">${esc(_inboxT('confirmation_note', 'Без подтверждения не уйдёт'))}</p>` : '';
      const outcome = ['sent', 'verified'].includes(card.status_chip) ? ' inbox-card-sent'
        : card.status_chip === 'failed' ? ' inbox-card-failed' : closed ? ' inbox-card-closed' : '';
      return `<div class="inbox-card${awaiting ? ' inbox-card-draft' : ''}${outcome}" data-request-id="${Number(card.request_id || 0)}">
        <div class="inbox-card-head">
          ${question}
          ${card.kind ? this._chip(_inboxT('kind_' + card.kind, card.kind)) : ''}
        </div>
        <div class="inbox-card-body">
        ${target}
        <div class="inbox-card-meta">
          ${meta}
        </div>
        ${this._draftPreview(card)}
        ${repeat}
        ${reason}
        ${delivery}
        ${failureText}
        ${this._draftInput(card)}
        <div class="inbox-card-actions">${this._actions(card)}</div>
        ${note}
        ${this._feedbackControls(card)}
        ${this._diagnostics(card)}
        </div>
      </div>`;
    }).join('');
    this._fillList(list, `${notice}${cardHtml}${this._footerFeedbackControls()}`, focus);
  },

  setFilter(filter) {
    const migrated = filter === 'history' ? 'sent' : filter === 'active' ? 'waiting' : filter;
    this.filter = ['waiting', 'sent', 'all'].includes(migrated) ? migrated : 'waiting';
    this.render();
  },

  _draftText(id) {
    const textarea = document.getElementById('inboxDraft' + id);
    return textarea ? textarea.value.trim() : '';
  },

  async _post(url, payload) {
    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || data.success === false) {
      const error = new Error(data.error || `HTTP ${response.status}`);
      error.status = response.status;
      error.data = data;
      throw error;
    }
    return data;
  },

  // I17: тело «Принять»/«Отклонить». У карточки, чьё поле — текст отправки
  // (черновик send_draft и ответ на входящее inbound_followup: поле заполнено
  // активной ревизией), текст поля уходит ЯВНЫМ draft_text — сервер отправит
  // ровно его (правка без «Изменить» не теряется). response для «Принять» пуст:
  // текстом отправки он не бывает.
  _SEND_TEXT_KINDS: ['send_draft', 'inbound_followup'],

  _answerPayload(id, action) {
    const card = (this.cards || []).find((item) => Number(item.request_id || 0) === Number(id || 0));
    const payload = { id, decision: action };
    if (card && this._SEND_TEXT_KINDS.includes(card.kind) && action === 'approve') {
      const textarea = document.getElementById('inboxDraft' + id);
      if (textarea) payload.draft_text = textarea.value.trim();
      return payload;
    }
    payload.response = this._draftText(id);
    return payload;
  },

  // Исход прошлой отправки неизвестен (захват пережил сбой): повтор — только
  // после явного подтверждения человека.
  async _answer(id, action) {
    const payload = this._answerPayload(id, action);
    try {
      await this._post('/api/user-requests/answer', payload);
    } catch (error) {
      if (!(action === 'approve' && error && error.data && error.data.confirm_resend_required)) throw error;
      const confirmed = await showAppConfirm(
        `${error.message} Отправить ещё раз?`,
        { title: 'Исход отправки неизвестен', confirmLabel: 'Отправить ещё раз', cancelLabel: 'Не отправлять' },
      );
      if (!confirmed) return;
      await this._post('/api/user-requests/answer', { ...payload, confirm_resend: true });
    }
  },

  _isBusy(id) {
    return !!(this._busyIds && this._busyIds.has(Number(id || 0)));
  },

  // I17: пока запрос по карточке идёт, её кнопки погашены, а повторный клик
  // не уходит на сервер (двойной «Принять» — не две отправки).
  _setBusy(id, busy) {
    const key = Number(id || 0);
    if (!this._busyIds) this._busyIds = new Set();
    if (busy) this._busyIds.add(key);
    else this._busyIds.delete(key);
    if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return;
    document.querySelectorAll(`.inbox-card[data-request-id="${key}"] .inbox-card-actions button`).forEach((btn) => {
      btn.disabled = busy;
      if (btn.classList && typeof btn.classList.toggle === 'function') btn.classList.toggle('btn-processing', busy);
    });
  },

  async runAction(id, action) {
    if (action === 'edit' || action === 'cancel_edit') {
      this._editDraft(id, action === 'cancel_edit');
      return;
    }
    let savedText = null;
    let closeEditor = false;
    if (action !== 'open_channel') {
      if (this._isBusy(id)) return;
      this._setBusy(id, true);
    }
    try {
      if (action === 'approve' || action === 'reject') {
        await this._answer(id, action);
      } else if (action === 'save_edit') {
        if (!this._editingDrafts?.has(Number(id)) || !this.cards.some(card =>
          Number(card.request_id) === Number(id) && card.actions.includes('edit'))) return;
        const text = this._draftText(id);
        if (!text) {
          showToast(_inboxT('draft_required', 'Введите текст черновика'), 'warning');
          return;
        }
        const saved = await this._post('/api/user-requests/draft-action', { id, action: 'edit', text });
        if (saved.success !== true) throw new Error(_inboxT('save_error', 'Не удалось сохранить правку.'));
        savedText = text;
      } else if (action === 'refresh') {
        await this._post('/api/user-requests/draft-action', { id, action: 'refresh_target' });
      } else if (action === 'convert_to_task') {
        await this._post('/api/user-requests/draft-action', { id, action: 'convert_to_task' });
      } else if (action === 'ignore_thread') {
        await this._post('/api/user-requests/draft-action', { id, action: 'ignore_thread' });
      } else if (action === 'open_channel') {
        await this.openChannel(id);
        return;
      }
      await this.load();
      if (savedText !== null && this._loadState === 'ready' && this._draftText(id) === savedText &&
          this.cards.some(card => Number(card.request_id) === Number(id) && String(card.draft_preview || '').trim() === savedText)) {
        closeEditor = true;
      }
      if (typeof userReqMgr !== 'undefined' && typeof userReqMgr.load === 'function') userReqMgr.load();
      if (typeof kernelMgr !== 'undefined' && typeof kernelMgr.loadApprovals === 'function') kernelMgr.loadApprovals();
    } catch (error) {
      showToast(_mgrUiError(error.message || error), 'error');
    } finally {
      if (action !== 'open_channel') this._setBusy(id, false);
      if (closeEditor) this._editDraftAfterSave(id);
    }
  },

  _editDraftAfterSave(id) {
    this._editingDrafts?.delete(Number(id));
    this._localInputs?.delete('inboxDraft' + id);
    this.render(false);
    document.getElementById('inboxEdit' + id)?.focus({ preventScroll: true });
  },

  async openChannel(id) {
    const card = this.cards.find((item) => Number(item.request_id || 0) === Number(id || 0));
    const ref = card ? String(card.open_channel_ref || '').trim() : '';
    if (!ref) {
      showToast(_inboxT('channel_missing', 'У карточки нет канала'), 'warning');
      return;
    }
    if (typeof switchTab === 'function') switchTab('channels');
    if (window.channelsMgr && typeof window.channelsMgr.openChannel === 'function') {
      await window.channelsMgr.openChannel(ref);
      return;
    }
    showToast(_inboxT('channel_unavailable', 'Панель каналов недоступна'), 'warning');
  },

  _feedbackComment(id, surface = '') {
    const card = this.cards.find((item) => Number(item.request_id || 0) === Number(id || 0)) || { request_id: Number(id || 0), kind: 'free_text' };
    const key = this._feedbackKey(card, surface || this._feedbackSurface(card));
    const input = document.getElementById('inboxFeedback' + key);
    return input ? input.value.trim() : '';
  },

  async sendFeedback(id, verdict, surface = '') {
    const card = this.cards.find((item) => Number(item.request_id || 0) === Number(id || 0))
      || (surface === 'free_text_footer' ? { request_id: 0, kind: 'free_text', feedback_context: {} } : null);
    if (!card) {
      showToast(_inboxT('card_missing', 'Карточка не найдена'), 'warning');
      return;
    }
    const comment = this._feedbackComment(id, surface);
    if (verdict === 'neutral' && !comment) {
      showToast(_inboxT('comment_required', 'Сначала добавьте комментарий'), 'warning');
      return;
    }
    try {
      const result = await this._post('/api/beta-feedback/submit', this._feedbackPayload(card, verdict, comment, surface));
      const input = document.getElementById('inboxFeedback' + this._feedbackKey(card, surface || this._feedbackSurface(card)));
      if (input) input.value = '';
      const failureKind = document.getElementById('inboxFailureKind' + this._feedbackKey(card, surface || this._feedbackSurface(card)));
      if (failureKind) failureKind.value = '';
      showToast(result.queued_for_relay ? _inboxT('feedback_queued', 'Отзыв ожидает отправки') : _inboxT('feedback_local', 'Отзыв сохранён локально'), 'success');
    } catch (error) {
      showToast(_mgrUiError(error.message || error), 'error');
    }
  },

  onFeedbackKey(event, id, surface = '') {
    if (event.key === 'Enter') {
      event.preventDefault();
      this.sendFeedback(id, 'neutral', surface);
    }
  },

  updateBadge() {
    const badge = document.getElementById('inboxPendingBadge');
    const pending = Number(this.counts.pending || 0);
    if (badge) {
      badge.hidden = !(pending > 0);
      badge.textContent = String(pending);
    }
    if (typeof setSidebarTabBadge === 'function') {
      setSidebarTabBadge('inbox', pending);
    }
  },
};

if (typeof window !== 'undefined') {
  window.inboxMgr = inboxMgr;
}
