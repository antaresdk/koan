const onboardingMgr = {
  state: null,
  wizardStep: 1,
  _escapeHandler: null,
  labels: {
    not_configured: 'не настроено',
    model_ready: 'модель готова',
    channel_connected: 'канал подключён',
    read_ok: 'чтение работает',
    send_ok: 'отправка готова',
    verified_ok: 'всё проверено',
  },
  async load() {
    try {
      const res = await fetch('/api/onboarding/state');
      if (!res.ok) throw new Error('onboarding state unavailable');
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
    const existing = document.getElementById('onboardingChip');
    const state = this.state || { readiness_state: 'not_configured', completed: false };
    const label = this.labels[state.readiness_state] || state.readiness_state || 'onboarding';
    const chip = existing || document.createElement('button');
    chip.id = 'onboardingChip';
    chip.type = 'button';
    chip.className = `onboarding-chip ${state.completed ? 'verified' : ''}`;
    chip.title = 'Настройка Koan';
    chip.textContent = label;
    chip.onclick = () => this.openPanel();
    if (!existing) host.appendChild(chip);
  },
  renderPanel() {
    let overlay = document.getElementById('onboardingOverlay');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.id = 'onboardingOverlay';
      overlay.className = 'onboarding-overlay';
      overlay.innerHTML = '<div class="onboarding-panel"><div class="onboarding-panel-head"><strong>Настройка Koan</strong><button type="button" id="onboardingCloseBtn">Закрыть</button></div><div id="onboardingPanelBody"></div></div>';
      document.body.appendChild(overlay);
      overlay.addEventListener('click', (event) => {
        if (event.target === overlay) this.closePanel();
      });
      document.getElementById('onboardingCloseBtn').onclick = () => this.closePanel();
      this._bindEscape();
    }
    const body = document.getElementById('onboardingPanelBody');
    if (!body || !this.state) return;
    const steps = this.state.steps || [];
    const model = this.stepData('model');
    const contours = this.stepData('contours');
    const dataRoot = this.stepData('data_root');
    const privacy = this.stepData('privacy');
    const telegram = this.stepData('telegram');
    const satellite = this.stepData('satellite_contacts');
    const email = this.stepData('email');
    const targetRefresh = this.stepData('target_refresh');
    const testSend = this.stepData('test_send');
    const defaultRoot = this.defaultDataRoot();
    const weakSlots = contours.weak_slots || {};
    const conscious = weakSlots.conscious || {};
    const subconscious = weakSlots.subconscious || {};
    body.innerHTML = `
      <div class="onboarding-readiness">${this.labels[this.state.readiness_state] || this.state.readiness_state}</div>
      <nav class="onboarding-wizard-nav" aria-label="Шаги настройки">
        <button type="button" class="onboarding-wizard-tab active" data-step="1" onclick="onboardingMgr.showWizardStep(1)">1. Мозг Koan</button>
        <button type="button" class="onboarding-wizard-tab" data-step="2" onclick="onboardingMgr.showWizardStep(2)">2. Общение</button>
        <button type="button" class="onboarding-wizard-tab" data-step="3" onclick="onboardingMgr.showWizardStep(3)">3. Первое задание</button>
      </nav>
      <div class="onboarding-wizard-step" data-step="1">
        <p class="onboarding-wizard-lead">Выберите провайдера и проверьте, что модель отвечает.</p>
        <div class="onboarding-fields">
          <label><span>Провайдер</span><select id="onboardingModelProvider">
            <option value="ollama" ${this.selected(model.provider, 'ollama')}>Ollama</option>
            <option value="openai_compat" ${this.selected(model.provider, 'openai_compat')}>OpenAI-совместимый</option>
          </select></label>
        </div>
        <p class="onboarding-wizard-hint">Рекомендуем <code>qwen3.5:9b</code> — она же служит визуальной (vision) моделью, поэтому одной модели хватает и для чата, и для распознавания экрана. Установка: <code>ollama pull qwen3.5:9b</code></p>
        <button type="button" class="onboarding-primary" onclick="onboardingMgr.saveModel()">Проверить</button>
        <details class="onboarding-details">
          <summary>Дополнительно</summary>
          <div class="onboarding-fields">
            <label><span>Адрес сервера</span><input id="onboardingModelBaseUrl" value="${this.attr(model.base_url || 'http://localhost:11434')}"></label>
            <label><span>Модель</span><input id="onboardingModelName" value="${this.attr(model.model || 'qwen3.5:9b')}"></label>
            <label><span>API-ключ</span><input id="onboardingModelApiKey" type="password" autocomplete="off" value=""></label>
          </div>
        </details>
        <details class="onboarding-details onboarding-expert">
          <summary>Для опытных</summary>
          <div class="onboarding-fields">
            <label><span>Сознательный контур</span><input id="onboardingConsciousModel" value="${this.attr(conscious.model || 'qwen3.5:9b')}"></label>
            <label><span>Подсознательный контур</span><input id="onboardingSubconsciousModel" value="${this.attr(subconscious.model || 'qwen3.5:9b')}"></label>
            <label class="onboarding-check"><input id="onboardingStrongEscalation" type="checkbox" ${(contours.strong_escalation || {}).enabled ? 'checked' : ''}><span>Сильный профиль эскалации</span></label>
            <label><span>Имя профиля</span><input id="onboardingStrongProfile" value="${this.attr((contours.strong_escalation || {}).profile_id || '')}"></label>
          </div>
          <button type="button" class="onboarding-secondary" onclick="onboardingMgr.saveContours()">Сохранить контуры</button>
        </details>
        <div class="onboarding-wizard-footer">
          <button type="button" class="onboarding-secondary" onclick="onboardingMgr.showWizardStep(2)">Далее →</button>
        </div>
      </div>
      <div class="onboarding-wizard-step onboarding-wizard-hidden" data-step="2">
        <p class="onboarding-wizard-lead">Подключите каналы, через которые Koan будет общаться.</p>
        <section class="onboarding-channel-card">
          <h3>Telegram</h3>
          <div class="onboarding-kv"><span>Статус</span><strong>${this.attr(telegram.connection_status || 'ожидание')}</strong></div>
          <div class="onboarding-kv"><span>Аккаунт</span><strong>${this.attr(telegram.account_label || 'не подключён')}</strong></div>
          <div class="onboarding-kv"><span>Цели</span><strong>${Number(telegram.targets_count || targetRefresh.targets_count || 0)}</strong></div>
          ${telegram.recovery || telegram.last_error ? `<div class="onboarding-recovery">${this.attr(telegram.recovery || telegram.last_error)}</div>` : ''}
          <div class="onboarding-actions-row">
            <button type="button" class="onboarding-primary" onclick="onboardingMgr.connectTelegram()">Подключить</button>
            <button type="button" class="onboarding-secondary" onclick="onboardingMgr.checkTelegram()">Проверить</button>
          </div>
        </section>
        <section class="onboarding-channel-card">
          <h3>Почта</h3>
          <div class="onboarding-kv"><span>Чтение</span><strong>${email.read_ok ? 'OK' : (email.skipped ? 'пропущено' : 'ожидание')}</strong></div>
          <div class="onboarding-kv"><span>Непрочитанных</span><strong>${Number(email.unread_count || 0)}</strong></div>
          ${email.recovery || email.last_error ? `<div class="onboarding-recovery">${this.attr(email.recovery || email.last_error)}</div>` : ''}
          <div class="onboarding-actions-row">
            <button type="button" class="onboarding-primary" onclick="onboardingMgr.checkEmailRead()">Проверить почту</button>
            <button type="button" class="onboarding-secondary" onclick="onboardingMgr.skipEmail()">Пропустить</button>
          </div>
        </section>
        <details class="onboarding-details">
          <summary>Дополнительно</summary>
          <input type="hidden" id="onboardingTelegramKey" value="${this.attr(telegram.channel_key || 'telegram:primary')}">
          <div class="onboarding-fields">
            <label><span>Ключ канала</span><input id="onboardingTelegramKeyVisible" value="${this.attr(telegram.channel_key || 'telegram:primary')}" oninput="document.getElementById('onboardingTelegramKey').value=this.value"></label>
            <label><span>Почтовый ящик</span><input id="onboardingMailboxRef" value="${this.attr(email.mailbox_label || 'primary')}"></label>
            <label><span>Устройство (спутник)</span><input id="onboardingSatelliteHint" value="${this.attr(satellite.device_hint || 'телефон')}"></label>
            <label><span>Цель теста</span><input id="onboardingTestSendTarget" value="${this.attr(testSend.target_ref || '')}" placeholder="telegram:primary:saved"></label>
            <label><span>Текст черновика</span><input id="onboardingTestSendText" value="Тестовый черновик из Koan."></label>
            <label><span>Папка данных</span><input id="onboardingDataRootPath" value="${this.attr(dataRoot.path || defaultRoot)}"></label>
          </div>
          <div class="onboarding-actions-row">
            <button type="button" class="onboarding-secondary" onclick="onboardingMgr.refreshTelegramTargets()">Обновить цели</button>
            <button type="button" class="onboarding-secondary" onclick="onboardingMgr.importSatelliteContacts()">Импорт контактов</button>
            <button type="button" class="onboarding-secondary" onclick="onboardingMgr.skipSatelliteContacts()">Пропустить контакты</button>
            <button type="button" class="onboarding-secondary" onclick="onboardingMgr.refreshAndTestRead()">Проверить чтение</button>
            <button type="button" class="onboarding-secondary" onclick="onboardingMgr.prepareTestSend()">Черновик отправки</button>
            <button type="button" class="onboarding-secondary" onclick="onboardingMgr.skipTestSend()">Пропустить отправку</button>
            <button type="button" class="onboarding-secondary" onclick="onboardingMgr.saveDataRoot()">Проверить путь данных</button>
          </div>
        </details>
        <div class="onboarding-wizard-footer">
          <button type="button" class="onboarding-secondary" onclick="onboardingMgr.showWizardStep(1)">← Назад</button>
          <button type="button" class="onboarding-secondary" onclick="onboardingMgr.showWizardStep(3)">Далее →</button>
        </div>
      </div>
      <div class="onboarding-wizard-step onboarding-wizard-hidden" data-step="3">
        <p class="onboarding-wizard-lead">Попробуйте первый сценарий — Koan подставит пример в чат.</p>
        <div class="onboarding-fields">
          <label class="onboarding-check"><input id="onboardingStoreLocal" type="checkbox" ${privacy.store_conversations_locally !== false ? 'checked' : ''}><span>Хранить переписку локально</span></label>
          <label class="onboarding-check"><input id="onboardingShareFeedback" type="checkbox" ${privacy.share_beta_feedback ? 'checked' : ''}><span>Отправлять отзыв бета-версии</span></label>
          <label class="onboarding-check"><input id="onboardingDiagnostics" type="checkbox" ${privacy.allow_diagnostics_bundle ? 'checked' : ''}><span>Разрешить диагностический пакет</span></label>
        </div>
        <button type="button" class="onboarding-secondary" onclick="onboardingMgr.savePrivacy()">Сохранить приватность</button>
        <button type="button" class="onboarding-primary onboarding-try-btn" onclick="onboardingMgr.tryFirstWorkflow()">Попробовать</button>
        <div class="onboarding-steps onboarding-steps-compact">
          ${steps.map((step) => `
            <div class="onboarding-step ${step.status}">
              <span>${step.title}</span>
              <strong>${step.status}</strong>
            </div>`).join('')}
        </div>
        <div class="onboarding-wizard-footer">
          <button type="button" class="onboarding-secondary" onclick="onboardingMgr.showWizardStep(2)">← Назад</button>
        </div>
      </div>
    `;
    this.showWizardStep(this.wizardStep || 1);
  },
  stepData(key) {
    const steps = (this.state && this.state.steps) || [];
    const step = steps.find((item) => item.key === key);
    return (step && step.data) || {};
  },
  defaultDataRoot() {
    const statePath = (this.state && this.state.config_paths && this.state.config_paths.state) || '';
    return statePath.replace(/[\\/]_config[\\/]onboarding\.json$/, '');
  },
  selected(value, expected) {
    return (value || 'ollama') === expected ? 'selected' : '';
  },
  attr(value) {
    return String(value || '')
      .replaceAll('&', '&amp;')
      .replaceAll('"', '&quot;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;');
  },
  async saveModel() {
    await this.saveStep('model', {
      provider: document.getElementById('onboardingModelProvider')?.value || 'ollama',
      base_url: document.getElementById('onboardingModelBaseUrl')?.value || 'http://localhost:11434',
      model: document.getElementById('onboardingModelName')?.value || 'qwen3.5:9b',
      api_key: document.getElementById('onboardingModelApiKey')?.value || '',
      validate: true,
    });
  },
  async saveContours() {
    await this.saveStep('contours', {
      weak_slots: {
        conscious: {
          provider: 'ollama',
          model: document.getElementById('onboardingConsciousModel')?.value || 'qwen3.5:9b',
        },
        subconscious: {
          provider: 'ollama',
          model: document.getElementById('onboardingSubconsciousModel')?.value || 'qwen3.5:9b',
        },
      },
      strong_escalation: {
        enabled: !!document.getElementById('onboardingStrongEscalation')?.checked,
        profile_id: document.getElementById('onboardingStrongProfile')?.value || '',
      },
      validate: true,
    });
  },
  async saveDataRoot() {
    await this.saveStep('data_root', {
      path: document.getElementById('onboardingDataRootPath')?.value || this.defaultDataRoot(),
    });
  },
  async savePrivacy() {
    await this.saveStep('privacy', {
      store_conversations_locally: !!document.getElementById('onboardingStoreLocal')?.checked,
      share_beta_feedback: !!document.getElementById('onboardingShareFeedback')?.checked,
      allow_diagnostics_bundle: !!document.getElementById('onboardingDiagnostics')?.checked,
    });
  },
  telegramKey() {
    return document.getElementById('onboardingTelegramKey')?.value || 'telegram:primary';
  },
  satelliteHint() {
    return document.getElementById('onboardingSatelliteHint')?.value || 'телефон';
  },
  mailboxRef() {
    return document.getElementById('onboardingMailboxRef')?.value || 'primary';
  },
  testSendTarget() {
    return document.getElementById('onboardingTestSendTarget')?.value || '';
  },
  testSendText() {
    return document.getElementById('onboardingTestSendText')?.value || 'Stage A test draft from Koan.';
  },
  async checkTelegram() {
    await this.saveStep('telegram', {
      channel_key: this.telegramKey(),
      action: 'status',
      validate: true,
    });
  },
  async connectTelegram() {
    await this.saveStep('telegram', {
      channel_key: this.telegramKey(),
      action: 'connect',
      validate: true,
    });
  },
  async refreshTelegramTargets() {
    await this.refreshAndTestRead();
    await this.checkTelegram();
  },
  async importSatelliteContacts() {
    await this.saveStep('satellite_contacts', {
      device_hint: this.satelliteHint(),
      action: 'import',
      validate: true,
    });
  },
  async skipSatelliteContacts() {
    await this.saveStep('satellite_contacts', {
      device_hint: this.satelliteHint(),
      action: 'skip',
      skipped: true,
    });
  },
  async checkEmailRead() {
    await this.saveStep('email', {
      mailbox_label: this.mailboxRef(),
      action: 'check',
      validate: true,
    });
  },
  async skipEmail() {
    await this.saveStep('email', {
      mailbox_label: this.mailboxRef(),
      action: 'skip',
      skipped: true,
    });
  },
  async refreshAndTestRead() {
    await this.saveStep('target_refresh', {
      channel_key: this.telegramKey(),
      validate: true,
    });
  },
  async prepareTestSend() {
    await this.saveStep('test_send', {
      target_ref: this.testSendTarget(),
      text: this.testSendText(),
      action: 'draft',
      validate: true,
    });
  },
  async skipTestSend() {
    await this.saveStep('test_send', {
      action: 'skip',
      skipped: true,
    });
  },
  async saveStep(step, payload) {
    const res = await fetch('/api/onboarding/step', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ step, payload }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) {
      if (typeof showToast === 'function') showToast(data.error || 'Onboarding step failed', 'error');
      return;
    }
    this.state = data;
    this.renderChip();
    this.renderPanel();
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
  showWizardStep(step) {
    this.wizardStep = step;
    const root = document.getElementById('onboardingPanelBody');
    if (!root) return;
    root.querySelectorAll('.onboarding-wizard-step').forEach((el) => {
      el.classList.toggle('onboarding-wizard-hidden', String(el.dataset.step) !== String(step));
    });
    root.querySelectorAll('.onboarding-wizard-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.step === String(step));
    });
  },
  openPanel() {
    this.renderPanel();
    const overlay = document.getElementById('onboardingOverlay');
    if (overlay) overlay.classList.add('visible');
    this._bindEscape();
  },
  closePanel() {
    const overlay = document.getElementById('onboardingOverlay');
    if (overlay) overlay.classList.remove('visible');
    this._unbindEscape();
  },
  tryFirstWorkflow() {
    const input = document.getElementById('input');
    if (!input) return;
    input.value = 'спроси Андрея, дошли ли деньги';
    input.focus();
    if (typeof autoResize === 'function') autoResize(input);
    this.closePanel();
  },
};