const _INBOX_I18N = {
  approve: { en: 'Approve', ru: 'Принять' },
  edit: { en: 'Edit', ru: 'Изменить' },
  reject: { en: 'Reject', ru: 'Отклонить' },
  refresh: { en: 'Refresh', ru: 'Обновить' },
  open_channel: { en: 'Open channel', ru: 'Открыть канал' },
  convert_to_task: { en: 'Convert to task', ru: 'Сделать задачей' },
  ignore_thread: { en: 'Ignore', ru: 'Игнорировать' },
  diagnostics_summary: { en: 'Diagnostics', ru: 'Подробности' },
  draft_placeholder: { en: 'Draft or reason', ru: 'Черновик или причина' },
  filter_inbox: { en: 'Inbox {count}', ru: 'Входящие {count}' },
  filter_history: { en: 'History {count}', ru: 'История {count}' },
  send_feedback: { en: 'Send feedback', ru: 'Отправить отзыв' },
  comment_placeholder: { en: 'Comment', ru: 'Комментарий' },
};

function _inboxLocale() {
  return typeof getActiveUiLocale === 'function' ? getActiveUiLocale() : 'ru';
}

function _inboxT(key, fallback, vars) {
  const locale = _inboxLocale();
  const bag = _INBOX_I18N[key];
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
  filter: 'active',

  async load() {
    const list = document.getElementById('inboxMgrList');
    if (list && !this.cards.length) {
      list.innerHTML = '<div class="mgr-loading"><span class="mgr-spinner"></span> Загрузка...</div>';
    }
    try {
      const response = await fetch('/api/inbox/feed');
      const data = await response.json();
      this.cards = Array.isArray(data.cards) ? data.cards : [];
      this.counts = data.counts || { active: 0, history: 0, pending: 0 };
      this.render();
      this.updateBadge();
    } catch (error) {
      console.error('inboxMgr.load', error);
      if (list) list.innerHTML = '<div class="inbox-empty">Не удалось загрузить Inbox.</div>';
    }
  },

  _filteredCards() {
    return this.cards.filter((card) => (card.filter || 'active') === this.filter);
  },

  _chip(label, extraClass = '') {
    if (!label) return '';
    return `<span class="inbox-chip ${extraClass}">${esc(label)}</span>`;
  },

  _statusChip(status) {
    const token = String(status || '').trim();
    return this._chip(token || 'pending', 'status-' + esc(token || 'pending'));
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
    const actions = Array.isArray(card.actions) ? card.actions : [];
    if (!actions.length) return '';
    const cardLabels = card.action_labels && typeof card.action_labels === 'object' ? card.action_labels : {};
    return actions.map((action) => {
      const cls = action === 'approve' ? 'btn primary' : (action === 'reject' || action === 'ignore_thread' ? 'btn' : 'btn');
      const label = cardLabels[action] || _inboxT(action, action);
      return `<button class="${cls}" type="button" onclick="inboxMgr.runAction(${Number(card.request_id || 0)}, '${esc(action)}')">${esc(label)}</button>`;
    }).join('');
  },

  _draftInput(card) {
    const actions = Array.isArray(card.actions) ? card.actions : [];
    if (!actions.includes('edit') && !actions.includes('approve') && !actions.includes('reject')) return '';
    const value = esc(card.draft_preview || '');
    return `<textarea class="inbox-draft-input" id="inboxDraft${Number(card.request_id || 0)}" placeholder="${esc(_inboxT('draft_placeholder', 'Черновик или причина'))}">${value}</textarea>`;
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
      ['', 'Failure kind'],
      ['wrong_tool_selected', 'Wrong tool'],
      ['missed_evidence', 'Missed evidence'],
      ['answered_when_should_have_drafted', 'Should draft'],
      ['drafted_when_should_have_answered', 'Should answer'],
      ['bad_packet_summary', 'Bad summary'],
      ['leaked_secret', 'Secret leak'],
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
    const submitLabel = options.submitLabel || 'Send';
    const optionHtml = this._failureKindOptions().map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`).join('');
    return `<div class="inbox-feedback${extraClass}" data-feedback-for="${id}" data-feedback-surface="${esc(surface)}">
      <button class="inbox-feedback-btn" type="button" title="Good result" onclick="inboxMgr.sendFeedback(${id}, 'up', '${esc(surface)}')">👍</button>
      <button class="inbox-feedback-btn" type="button" title="Bad result" onclick="inboxMgr.sendFeedback(${id}, 'down', '${esc(surface)}')">👎</button>
      <select class="inbox-feedback-kind" id="inboxFailureKind${esc(key)}" title="Failure kind">${optionHtml}</select>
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

  render() {
    const bar = document.getElementById('inboxFilterBar');
    if (bar) {
      const pending = Number(this.counts.pending || 0);
      const filters = [
        { id: 'active', label: _inboxT('filter_inbox', 'Входящие {count}', { count: pending }) },
        { id: 'history', label: _inboxT('filter_history', 'История {count}', { count: Number(this.counts.history || 0) }) },
      ];
      bar.innerHTML = filters.map((filter) => (
        `<button class="inbox-filter-btn${this.filter === filter.id ? ' active' : ''}" type="button" onclick="inboxMgr.setFilter('${filter.id}')">${esc(filter.label)}</button>`
      )).join('');
    }

    const list = document.getElementById('inboxMgrList');
    if (!list) return;
    const cards = this._filteredCards();
    if (!cards.length) {
      list.innerHTML = `<div class="inbox-empty">${this.filter === 'history' ? 'История пуста.' : 'В Inbox пока нет карточек.'}</div>${this._footerFeedbackControls()}`;
      return;
    }
    const cardHtml = cards.map((card) => {
      const meta = [
        card.account_identity ? this._chip(card.account_identity) : '',
        card.risk_chip ? this._chip(card.risk_chip) : '',
        this._statusChip(card.status_chip),
        card.next_action ? this._chip(card.next_action) : '',
      ].filter(Boolean).join('');
      const reason = card.reason_summary ? `<div class="inbox-text">${esc(card.reason_summary)}</div>` : '';
      const delivery = card.delivery_summary ? `<div class="inbox-text">${esc(card.delivery_summary)}</div>` : '';
      const question = card.question ? `<div class="inbox-card-title">${esc(card.question)}</div>` : `<div class="inbox-card-title">${esc(card.target_label || 'Inbox item')}</div>`;
      return `<div class="inbox-card" data-request-id="${Number(card.request_id || 0)}">
        <div class="inbox-card-head">
          ${question}
          ${card.kind ? this._chip(card.kind) : ''}
        </div>
        <div class="inbox-card-meta">
          ${card.target_label ? this._chip(card.target_label) : ''}
          ${meta}
        </div>
        ${card.draft_preview ? `<div class="inbox-text">${esc(card.draft_preview)}</div>` : ''}
        ${reason}
        ${delivery}
        ${this._draftInput(card)}
        <div class="inbox-card-actions">${this._actions(card)}</div>
        ${this._feedbackControls(card)}
        ${this._diagnostics(card)}
      </div>`;
    }).join('');
    list.innerHTML = `${cardHtml}${this._footerFeedbackControls()}`;
  },

  setFilter(filter) {
    this.filter = filter === 'history' ? 'history' : 'active';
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
      throw new Error(data.error || `HTTP ${response.status}`);
    }
    return data;
  },

  async runAction(id, action) {
    try {
      if (action === 'approve' || action === 'reject') {
        await this._post('/api/user-requests/answer', {
          id,
          decision: action,
          response: this._draftText(id),
        });
      } else if (action === 'edit') {
        const text = this._draftText(id);
        if (!text) {
          showToast('Введите текст черновика', 'warning');
          return;
        }
        await this._post('/api/user-requests/draft-action', { id, action: 'edit', text });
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
      if (typeof userReqMgr !== 'undefined' && typeof userReqMgr.load === 'function') userReqMgr.load();
      if (typeof kernelMgr !== 'undefined' && typeof kernelMgr.loadApprovals === 'function') kernelMgr.loadApprovals();
    } catch (error) {
      showToast(_mgrUiError(error.message || error), 'error');
    }
  },

  async openChannel(id) {
    const card = this.cards.find((item) => Number(item.request_id || 0) === Number(id || 0));
    const ref = card ? String(card.open_channel_ref || '').trim() : '';
    if (!ref) {
      showToast('У карточки нет канала', 'warning');
      return;
    }
    if (typeof switchTab === 'function') switchTab('channels');
    if (window.channelsMgr && typeof window.channelsMgr.openChannel === 'function') {
      await window.channelsMgr.openChannel(ref);
      return;
    }
    showToast('Панель каналов недоступна', 'warning');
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
      showToast('Inbox card not found', 'warning');
      return;
    }
    const comment = this._feedbackComment(id, surface);
    if (verdict === 'neutral' && !comment) {
      showToast('Add a comment first', 'warning');
      return;
    }
    try {
      const result = await this._post('/api/beta-feedback/submit', this._feedbackPayload(card, verdict, comment, surface));
      const input = document.getElementById('inboxFeedback' + this._feedbackKey(card, surface || this._feedbackSurface(card)));
      if (input) input.value = '';
      const failureKind = document.getElementById('inboxFailureKind' + this._feedbackKey(card, surface || this._feedbackSurface(card)));
      if (failureKind) failureKind.value = '';
      showToast(result.queued_for_relay ? 'Feedback queued' : 'Feedback saved locally', 'success');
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
      badge.style.display = pending > 0 ? 'inline' : 'none';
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