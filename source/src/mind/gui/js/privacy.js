const privacyMgr = {
  state: null,
  _escapeHandler: null,
  async load() {
    try {
      const res = await fetch('/api/privacy/state');
      if (!res.ok) throw new Error('privacy state unavailable');
      this.state = await res.json();
      this.renderChip();
      this.renderPanel();
    } catch (_e) {
      this.state = null;
      this.renderChip();
    }
  },
  renderChip() {
    const host = document.getElementById('headerStatusHost');
    if (!host) return;
    const existing = document.getElementById('privacyChip');
    const chip = existing || document.createElement('button');
    chip.id = 'privacyChip';
    chip.type = 'button';
    chip.className = 'privacy-chip';
    chip.title = 'Приватность и данные';
    chip.textContent = 'приватность';
    chip.onclick = () => this.openPanel();
    if (!existing) host.appendChild(chip);
  },
  renderPanel() {
    let overlay = document.getElementById('privacyOverlay');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.id = 'privacyOverlay';
      overlay.className = 'privacy-overlay';
      overlay.innerHTML = '<div class="privacy-panel"><div class="privacy-panel-head"><strong>Приватность</strong><button type="button" id="privacyCloseBtn">Закрыть</button></div><div id="privacyPanelBody"></div></div>';
      document.body.appendChild(overlay);
      overlay.addEventListener('click', (event) => {
        if (event.target === overlay) this.closePanel();
      });
      document.getElementById('privacyCloseBtn').onclick = () => this.closePanel();
      this._bindEscape();
    }
    const body = document.getElementById('privacyPanelBody');
    if (!body || !this.state?.sections) return;
    const header = this.state.header || {};
    const sections = this.state.sections || {};
    const local = sections.local_storage || {};
    const model = sections.model_exposure || {};
    const relay = sections.relay_exposure || {};
    const redaction = sections.redaction_policy || {};
    const deletion = sections.deletion_controls || {};
    const people = Array.isArray(deletion.people) ? deletion.people : [];
    const channels = Array.isArray(deletion.channels) ? deletion.channels : [];
    body.innerHTML = `
      <div class="privacy-summary-row">
        <span class="privacy-pill ${header.store_conversations_locally ? 'on' : ''}">local storage ${header.store_conversations_locally ? 'on' : 'off'}</span>
        <span class="privacy-pill ${header.share_beta_feedback ? 'on' : ''}">beta feedback ${header.share_beta_feedback ? 'on' : 'off'}</span>
        <span class="privacy-pill ${header.allow_diagnostics_bundle ? 'on' : ''}">diagnostics ${header.allow_diagnostics_bundle ? 'on' : 'off'}</span>
      </div>
      <div class="privacy-grid">
        <section class="privacy-section privacy-section-wide">
          <h3>${this.esc(local.title || 'Local storage summary')}</h3>
          <div class="privacy-kv"><span>Data root</span><strong>${this.esc(local.data_root || '—')}</strong></div>
          <div class="privacy-kv"><span>Areas</span><strong>${Number(local.summary?.areas || 0)}</strong></div>
          <div class="privacy-kv"><span>Activities</span><strong>${Number(local.summary?.activities || 0)}</strong></div>
          <div class="privacy-kv"><span>Reflections</span><strong>${Number(local.summary?.reflections || 0)}</strong></div>
          <div class="privacy-list">${(local.stores || []).map((item) => `<div class="privacy-line">${this.esc(item)}</div>`).join('')}</div>
        </section>
        <section class="privacy-section privacy-section-wide">
          <h3>${this.esc(model.title || 'Model exposure summary')}</h3>
          <div class="privacy-contours">${(model.contours || []).map((item) => `
            <div class="privacy-contour-card">
              <div class="privacy-contour-head"><strong>${this.esc(item.id || '')}</strong><span>${this.esc(item.model || '')}</span></div>
              <div class="privacy-line"><span>Reads:</span> ${this.esc(item.reads || '')}</div>
              <div class="privacy-line"><span>Writes:</span> ${this.esc(item.writes || '')}</div>
              <div class="privacy-line"><span>Boundary:</span> ${this.esc(item.write_boundary || '')}</div>
              <div class="privacy-tool-list">${(item.tool_whitelist || []).map((tool) => `<span class="privacy-tool-chip">${this.esc(tool)}</span>`).join('')}</div>
            </div>`).join('')}</div>
          <div class="privacy-escalation">Strong escalation: <strong>${model.strong_escalation?.enabled ? 'enabled' : 'off'}</strong>${model.strong_escalation?.profile_id ? ` · ${this.esc(model.strong_escalation.profile_id)}` : ''} · last 24h: <strong>${model.strong_escalation?.used_last_24h ? 'used' : 'clear'}</strong></div>
        </section>
        <section class="privacy-section">
          <h3>${this.esc(relay.title || 'Relay exposure summary')}</h3>
          <div class="privacy-kv"><span>Scope</span><strong>${this.esc(relay.scope || 'beta_feedback only')}</strong></div>
          <div class="privacy-kv"><span>Share beta_feedback</span><strong>${relay.share_beta_feedback ? 'yes' : 'no'}</strong></div>
          <div class="privacy-kv"><span>Allow diagnostics</span><strong>${relay.allow_diagnostics_bundle ? 'yes' : 'no'}</strong></div>
          <div class="privacy-line">${this.esc(relay.writes || '')}</div>
        </section>
        <section class="privacy-section">
          <h3>${this.esc(redaction.title || 'Redaction policy')}</h3>
          <div class="privacy-list">${(redaction.rules || []).map((item) => `<div class="privacy-line">${this.esc(item)}</div>`).join('')}</div>
          <button type="button" class="privacy-secondary privacy-export-btn" onclick="privacyMgr.exportDiagnostics()">Export diagnostics</button>
        </section>
        <section class="privacy-section privacy-section-wide">
          <h3>${this.esc(deletion.title || 'Deletion controls')}</h3>
          <div class="privacy-delete-columns">
            <div>
              <div class="privacy-subhead">Persons</div>
              <div class="privacy-action-list">${people.length ? people.map((item) => `
                <div class="privacy-action-row">
                  <div>
                    <strong>${this.esc(item.display_name || item.person_id || '')}</strong>
                    ${item.conversation_blacklisted ? '<div class="privacy-muted">conversation blacklisted</div>' : ''}
                  </div>
                  <button type="button" class="privacy-danger" onclick="privacyMgr.forgetPerson('${this.attr(item.person_id || '')}', '${this.attr(item.display_name || item.person_id || '')}')">Forget</button>
                </div>`).join('') : '<div class="privacy-muted">No persons yet.</div>'}</div>
            </div>
            <div>
              <div class="privacy-subhead">Channels</div>
              <div class="privacy-action-list">${channels.length ? channels.map((item) => `
                <div class="privacy-action-row">
                  <div>
                    <strong>${this.esc(item.title || item.channel_key || '')}</strong>
                    <div class="privacy-muted">${this.esc(item.channel_key || '')}${item.category ? ` · ${this.esc(item.category)}` : ''}</div>
                  </div>
                  <div class="privacy-action-buttons">
                    <button type="button" class="privacy-danger" onclick="privacyMgr.forgetChannel('${this.attr(item.channel_key || '')}')">Forget</button>
                    <button type="button" class="privacy-secondary" onclick="privacyMgr.revokeChannel('${this.attr(item.channel_key || '')}')">Revoke</button>
                  </div>
                </div>`).join('') : '<div class="privacy-muted">No channels yet.</div>'}</div>
            </div>
          </div>
        </section>
      </div>
    `;
  },
  esc(value) {
    return String(value || '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;');
  },
  attr(value) {
    return this.esc(value).replaceAll("'", '&#39;');
  },
  async post(path, payload) {
    const res = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.success === false) {
      throw new Error(data.error || 'Request failed');
    }
    return data;
  },
  async forgetPerson(personId, displayName) {
    const ok = await showAppConfirm(`Forget ${displayName}?`, { confirmLabel: 'Forget' });
    if (!ok) return;
    try {
      const payload = await this.post('/api/privacy/forget-person', { person_id: personId });
      if (typeof showToast === 'function') showToast(payload.summary || `Forgot ${displayName}`, 'success');
      await this.load();
      if (typeof personMgr !== 'undefined' && typeof personMgr.load === 'function') personMgr.load();
    } catch (error) {
      if (typeof showToast === 'function') showToast(error.message || error, 'error');
    }
  },
  async forgetChannel(channelKey) {
    const ok = await showAppConfirm(`Forget ${channelKey}?`, { confirmLabel: 'Forget' });
    if (!ok) return;
    try {
      await this.post('/api/privacy/forget-channel', { channel_key: channelKey });
      if (typeof showToast === 'function') showToast(`Forgot ${channelKey}`, 'success');
      await this.load();
      if (typeof channelsMgr !== 'undefined' && typeof channelsMgr.load === 'function') channelsMgr.load();
    } catch (error) {
      if (typeof showToast === 'function') showToast(error.message || error, 'error');
    }
  },
  async revokeChannel(channelKey) {
    const ok = await showAppConfirm(`Revoke ${channelKey}?`, { confirmLabel: 'Revoke' });
    if (!ok) return;
    try {
      await this.post('/api/privacy/revoke-channel', { channel_key: channelKey });
      if (typeof showToast === 'function') showToast(`Revoked ${channelKey}`, 'success');
      await this.load();
      if (typeof channelsMgr !== 'undefined' && typeof channelsMgr.load === 'function') channelsMgr.load();
    } catch (error) {
      if (typeof showToast === 'function') showToast(error.message || error, 'error');
    }
  },
  async exportDiagnostics() {
    try {
      const payload = await this.post('/api/privacy/export-diagnostics', {});
      const size = Number(payload.size_bytes || 0);
      const label = size > 0 ? `${Math.round(size / 1024)} KB` : 'ready';
      if (typeof showToast === 'function') showToast(`Diagnostics bundle exported (${label})`, 'success');
    } catch (error) {
      if (typeof showToast === 'function') showToast(error.message || error, 'error');
    }
  },
  _bindEscape() {
    if (this._escapeHandler) return;
    this._escapeHandler = (event) => {
      if (event.key === 'Escape') this.closePanel();
    };
    document.addEventListener('keydown', this._escapeHandler);
  },
  _unbindEscape() {
    if (!this._escapeHandler) return;
    document.removeEventListener('keydown', this._escapeHandler);
    this._escapeHandler = null;
  },
  openPanel() {
    this.renderPanel();
    const overlay = document.getElementById('privacyOverlay');
    if (overlay) overlay.classList.add('visible');
    this._bindEscape();
  },
  closePanel() {
    const overlay = document.getElementById('privacyOverlay');
    if (overlay) overlay.classList.remove('visible');
    this._unbindEscape();
  },
};