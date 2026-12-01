const privacyMgr = {
  state: null,
  _returnWorkspace: 'chat',
  _returnFocus: null,
  _loadVersion: 0,
  _renderPending: false,
  _destructiveActionPending: false,
  actionText(action, key, fallback, values = {}) {
    const config = typeof getUiComponentConfig === 'function'
      ? (getUiComponentConfig('privacy_actions') || {}) : {};
    const template = config[action]?.[key] || fallback;
    return String(template).replace(/\{(name|channel_key)\}/g, (match, field) =>
      Object.hasOwn(values, field) ? String(values[field]) : match);
  },
  label(key) {
    return this.actionText('labels', key, key);
  },
  nativeText(value) {
    const text = String(value ?? '');
    return this.actionText('native_text', text, text);
  },
  flag(value, yes = 'on', no = 'off') {
    return this.label(value === true ? yes : value === false ? no : 'unknown');
  },
  count(value) {
    return Number.isSafeInteger(value) && value >= 0 ? String(value) : '—';
  },
  async load() {
    const version = ++this._loadVersion;
    try {
      const res = await fetch('/api/privacy/state');
      if (!res.ok) throw new Error('privacy state unavailable');
      const state = await res.json();
      if (state?.success !== true || state.schema !== 'privacy.panel.v1' ||
          !state.sections || typeof state.sections !== 'object' || Array.isArray(state.sections)) {
        throw new Error('invalid privacy state');
      }
      if (version !== this._loadVersion) return;
      this.state = state;
    } catch (_e) {
      if (version !== this._loadVersion) return;
      this.state = null;
    }
    this.renderDataFooter();
    this.renderChip();
    this.renderPanel();
  },
  renderDataFooter() {
    const footer = document.getElementById('sidebarDataFooter');
    const label = document.getElementById('sidebarDataPath');
    if (!footer || !label) return;
    const local = this.state?.sections?.local_storage;
    const validSource = ['tools.data_root', 'mind.data_root', 'mind.store_dir'].includes(local?.data_root_source);
    const path = typeof local?.data_root === 'string' ? local.data_root.trim() : '';
    const valid = this.state?.success === true && this.state?.schema === 'privacy.panel.v1' && validSource && path.length > 0;
    label.replaceChildren();
    if (valid) {
      // A configured filesystem path is a technical value, not an interface key.
      const value = document.createElement('code');
      value.className = 'sidebar-data-value';
      value.textContent = path;
      label.append(document.createTextNode('Данные: '), value);
    }
    footer.hidden = !valid;
  },
  renderChip() {
    const host = document.getElementById('headerStatusHost');
    if (!host) return;
    const existing = document.getElementById('privacyChip');
    const chip = existing || document.createElement('button');
    chip.id = 'privacyChip';
    chip.type = 'button';
    chip.className = 'privacy-chip';
    chip.title = this.actionText('page', 'title', 'Данные и приватность');
    chip.textContent = this.actionText('page', 'chip_label', 'приватность');
    chip.onclick = () => this.openPanel();
    if (!existing) host.insertBefore(chip, document.getElementById('onboardingChip'));
  },
  renderPanel() {
    const title = document.getElementById('privacyPageTitle');
    if (title) title.textContent = this.actionText('page', 'title', 'Данные и приватность');
    const close = document.getElementById('privacyCloseBtn');
    if (close) {
      close.textContent = this.actionText('page', 'close_label', 'Назад');
      close.onclick = () => this.closePanel();
    }
    // Keep the dialog's originating control alive until confirmation and POST settle.
    if (this._destructiveActionPending) {
      this._renderPending = true;
      return;
    }
    this._renderPending = false;
    const body = document.getElementById('privacyPanelBody');
    if (!body) return;
    const focused = body.contains(document.activeElement) ? document.activeElement : null;
    const action = focused?.dataset.privacyAction;
    const target = focused?.dataset.privacyTarget;
    const restoreFocus = () => {
      if (!focused || document.getElementById('workspacePanelPrivacy')?.hidden) return;
      const replacement = Array.from(body.querySelectorAll('[data-privacy-action]')).find(button =>
        button.dataset.privacyAction === action && button.dataset.privacyTarget === target);
      (replacement || title)?.focus({preventScroll: true});
    };
    if (!this.state?.sections) {
      body.innerHTML = `<p role="status" class="privacy-muted">${this.esc(this.actionText('page', 'unavailable', 'Не удалось загрузить сведения о приватности'))}</p>`;
      restoreFocus();
      return;
    }
    const header = this.state.header || {};
    const sections = this.state.sections || {};
    const local = sections.local_storage || {};
    const model = sections.model_exposure || {};
    const relay = sections.relay_exposure || {};
    const redaction = sections.redaction_policy || {};
    const deletion = sections.deletion_controls || {};
    const people = Array.isArray(deletion.people) ? deletion.people : [];
    const channels = Array.isArray(deletion.channels) ? deletion.channels : [];
    const label = key => this.esc(this.label(key));
    const native = value => this.esc(this.nativeText(value));
    const list = value => Array.isArray(value) ? value : [];
    const field = (key, value) => `<div class="privacy-kv"><span>${label(key)}</span><strong>${this.esc(value)}</strong></div>`;
    body.innerHTML = `
      <div class="privacy-summary-row">
        ${[['local_storage', header.store_conversations_locally], ['feedback', header.share_beta_feedback],
          ['diagnostics', header.allow_diagnostics_bundle]].map(([key, value]) =>
            `<span class="privacy-pill ${value === true ? 'on' : ''}">${label(key)}: ${this.esc(this.flag(value))}</span>`).join('')}
      </div>
      <div class="privacy-grid">
        <div class="privacy-primary">
          <section class="privacy-section" data-privacy-section="local">
            <h2>${label('local_title')}</h2>
            ${field('data_root', local.data_root || '—')}
            <div class="privacy-counts">${['areas', 'activities', 'predictions', 'reflections', 'episodes'].map(key =>
              `<div class="privacy-kv" data-privacy-count="${key}"><span>${label(key)}</span><strong>${this.count(local.summary?.[key])}</strong></div>`).join('')}</div>
            <details class="privacy-details"><summary>${label('stores')}</summary>
              <div class="privacy-list privacy-technical">${list(local.stores).map(item => `<div>${this.esc(item)}</div>`).join('')}</div>
            </details>
          </section>
          <section class="privacy-section" data-privacy-section="models">
            <h2>${label('model_title')}</h2>
            <div class="privacy-contours">${list(model.contours).length ? model.contours.map(item => `
              <div class="privacy-contour-card">
                <div class="privacy-contour-head"><h3>${native(item.id)}</h3><span>${this.esc(item.model || '—')}</span></div>
                <div class="privacy-line"><span>${label('reads')}:</span> ${native(item.reads)}</div>
                <div class="privacy-line"><span>${label('writes')}:</span> ${native(item.writes)}</div>
                <div class="privacy-line"><span>${label('boundary')}:</span> ${native(item.write_boundary)}</div>
                <details class="privacy-details"><summary>${label('tools')}</summary>
                  <div class="privacy-tool-list">${list(item.tool_whitelist).map(tool => `<span class="privacy-tool-chip">${this.esc(tool)}</span>`).join('')}</div>
                </details>
              </div>`).join('') : `<p class="privacy-muted">${label('no_contours')}</p>`}</div>
            ${field('strong', this.flag(model.strong_escalation?.enabled))}
            ${field('used', this.flag(model.strong_escalation?.used_last_24h, 'yes', 'no'))}
            ${model.strong_escalation?.profile_id ? `<details class="privacy-details"><summary>${label('details')}</summary><div class="privacy-technical">${this.esc(model.strong_escalation.profile_id)}</div></details>` : ''}
          </section>
          <section class="privacy-section" data-privacy-section="deletion">
            <h2>${label('deletion_title')}</h2>
            <h3 class="privacy-subhead">${label('people')}</h3>
            <div class="privacy-action-list">${people.length ? people.map(item => `
              <div class="privacy-action-row">
                <div><strong>${this.esc(item.display_name || this.label('unnamed_person'))}</strong>
                  ${item.conversation_blacklisted ? `<div class="privacy-muted">${label('blacklisted')}</div>` : ''}
                </div>
                <button type="button" class="privacy-danger" data-privacy-action="forgetPerson" data-privacy-target="${this.esc(item.person_id || '')}" data-privacy-name="${this.esc(item.display_name || item.person_id || '')}">${this.esc(this.actionText('forget_person', 'button_label', 'Забыть'))}</button>
              </div>`).join('') : `<div class="privacy-muted">${label('no_people')}</div>`}</div>
            <h3 class="privacy-subhead">${label('channels')}</h3>
            <div class="privacy-action-list">${channels.length ? channels.map(item => `
              <div class="privacy-action-row">
                <div><strong>${this.esc(item.title || this.label('unnamed_channel'))}</strong>
                  <details class="privacy-details"><summary>${label('details')}</summary><div class="privacy-technical">${this.esc(item.channel_key || '')}${item.category ? ` · ${this.esc(item.category)}` : ''}</div></details>
                </div>
                <div class="privacy-action-buttons">
                  <button type="button" class="privacy-danger" data-privacy-action="forgetChannel" data-privacy-target="${this.esc(item.channel_key || '')}">${this.esc(this.actionText('forget_channel', 'button_label', 'Забыть'))}</button>
                  <button type="button" class="privacy-secondary" data-privacy-action="revokeChannel" data-privacy-target="${this.esc(item.channel_key || '')}">${this.esc(this.actionText('revoke_channel', 'button_label', 'Отозвать'))}</button>
                </div>
              </div>`).join('') : `<div class="privacy-muted">${label('no_channels')}</div>`}</div>
          </section>
        </div>
        <div class="privacy-aside">
          <section class="privacy-section" data-privacy-section="relay">
            <h2>${label('relay_title')}</h2>
            ${field('scope', this.nativeText(relay.scope || '—'))}
            ${field('feedback', this.flag(relay.share_beta_feedback, 'yes', 'no'))}
            ${field('diagnostics', this.flag(relay.allow_diagnostics_bundle, 'yes', 'no'))}
            <div class="privacy-line">${native(relay.writes)}</div>
          </section>
          <section class="privacy-section" data-privacy-section="diagnostics">
            <h2>${label('redaction_title')}</h2>
            <div class="privacy-list">${list(redaction.rules).map(item => `<div class="privacy-line">${native(item)}</div>`).join('')}</div>
            <button type="button" class="privacy-secondary privacy-export-btn" onclick="privacyMgr.exportDiagnostics()">${label('export')}</button>
          </section>
        </div>
      </div>
    `;
    body.querySelectorAll('[data-privacy-action]').forEach(button => {
      button.onclick = () => this[button.dataset.privacyAction](button.dataset.privacyTarget, button.dataset.privacyName);
    });
    restoreFocus();
  },
  esc(value) {
    return String(value || '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;');
  },
  _finishDestructiveAction() {
    this._destructiveActionPending = false;
    if (this._renderPending) this.renderPanel();
  },
  async post(path, payload) {
    const res = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.success !== true) {
      throw new Error(data.error || 'Не удалось выполнить запрос');
    }
    return data;
  },
  async forgetPerson(personId, displayName) {
    if (this._destructiveActionPending) return;
    this._destructiveActionPending = true;
    try {
      const name = displayName || personId;
      const ok = await showAppConfirm(
        this.actionText('forget_person', 'message', 'Забыть человека «{name}»? Будут удалены профиль, идентификаторы, связи, связанные факты и личные записи; сведения о нём в наблюдениях будут очищены.', {name}),
        { title: this.actionText('forget_person', 'title', 'Забыть человека'),
          confirmLabel: this.actionText('forget_person', 'confirm_label', 'Забыть') });
      if (!ok) return;
      await this.post('/api/privacy/forget-person', { person_id: personId });
      if (typeof showToast === 'function') showToast(this.actionText('forget_person', 'success_message', 'Человек «{name}» забыт', {name}), 'success');
      await this.load();
      if (typeof personMgr !== 'undefined' && typeof personMgr.load === 'function') personMgr.load();
    } catch (error) {
      if (typeof showToast === 'function') showToast(error.message || error, 'error');
    } finally {
      this._finishDestructiveAction();
    }
  },
  async forgetChannel(channelKey) {
    if (this._destructiveActionPending) return;
    this._destructiveActionPending = true;
    try {
      const ok = await showAppConfirm(
        this.actionText('forget_channel', 'message', 'Забыть канал «{channel_key}»? Будут удалены запись канала, его сообщения и вложенные каналы с их сообщениями.', {channel_key: channelKey}),
        { title: this.actionText('forget_channel', 'title', 'Забыть канал'),
          confirmLabel: this.actionText('forget_channel', 'confirm_label', 'Забыть') });
      if (!ok) return;
      await this.post('/api/privacy/forget-channel', { channel_key: channelKey });
      if (typeof showToast === 'function') showToast(this.actionText('forget_channel', 'success_message', 'Канал «{channel_key}» забыт', {channel_key: channelKey}), 'success');
      await this.load();
      if (typeof channelsMgr !== 'undefined' && typeof channelsMgr.load === 'function') channelsMgr.load();
    } catch (error) {
      if (typeof showToast === 'function') showToast(error.message || error, 'error');
    } finally {
      this._finishDestructiveAction();
    }
  },
  async revokeChannel(channelKey) {
    if (this._destructiveActionPending) return;
    this._destructiveActionPending = true;
    try {
      const ok = await showAppConfirm(
        this.actionText('revoke_channel', 'message', 'Отозвать канал «{channel_key}»? Адаптер канала будет отключён; запись канала, его сообщения и вложенные каналы будут удалены.', {channel_key: channelKey}),
        { title: this.actionText('revoke_channel', 'title', 'Отозвать канал'),
          confirmLabel: this.actionText('revoke_channel', 'confirm_label', 'Отозвать') });
      if (!ok) return;
      const payload = await this.post('/api/privacy/revoke-channel', { channel_key: channelKey });
      if (payload.deleted?.success !== true) {
        const message = this.actionText('revoke_channel', 'partial_error', 'Отзыв канала выполнен не полностью. Не удалось подтвердить удаление его данных.');
        throw new Error(`${message} Канал «${channelKey}»${payload.unregistered ? ' (адаптер отключён)' : ''}: ${payload.deleted?.error || 'неполный ответ сервера'}`);
      }
      if (typeof showToast === 'function') showToast(this.actionText('revoke_channel', 'success_message', 'Канал «{channel_key}» отозван', {channel_key: channelKey}), 'success');
      await this.load();
      if (typeof channelsMgr !== 'undefined' && typeof channelsMgr.load === 'function') channelsMgr.load();
    } catch (error) {
      if (typeof showToast === 'function') showToast(error.message || error, 'error');
    } finally {
      this._finishDestructiveAction();
    }
  },
  async exportDiagnostics() {
    try {
      const payload = await this.post('/api/privacy/export-diagnostics', {});
      const size = Number(payload.size_bytes || 0);
      const label = size > 0 ? `${Math.round(size / 1024)} КБ` : 'готово';
      if (typeof showToast === 'function') showToast(`Диагностика подготовлена (${label})`, 'success');
    } catch (error) {
      if (typeof showToast === 'function') showToast(error.message || error, 'error');
    }
  },
  openPanel() {
    if (workspaceMgr.active() !== 'privacy') {
      this._returnWorkspace = workspaceMgr.active();
      this._returnFocus = document.activeElement;
    }
    this.renderPanel();
    workspaceMgr.open('privacy');
    if (window.innerWidth <= 768) {
      document.getElementById('sidebar')?.classList.add('collapsed');
      if (typeof applyMobileSidebarState === 'function') applyMobileSidebarState();
    }
  },
  closePanel() {
    if (workspaceMgr.active() !== 'privacy' || this._destructiveActionPending) return;
    workspaceMgr.open(this._returnWorkspace);
    if (this._returnFocus?.isConnected && this._returnFocus.getClientRects().length) {
      this._returnFocus.focus({preventScroll: true});
    }
    this._returnFocus = null;
  },
};
