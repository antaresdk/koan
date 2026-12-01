const onboardingMgr = {
  state: null,
  wizardStep: 1,
  _escapeHandler: null,
  _returnFocus: null,
  _autoOpenHandled: false,
  _busy: false,
  error: '',
  firstTask: '',
  formDraft: {},
  labels: {
    not_configured: 'не настроено',
    model_ready: 'связь с провайдером проверена',
    channel_connected: 'канал подключён',
    read_ok: 'чтение работает',
    send_ok: 'отправка готова',
    verified_ok: 'всё проверено',
  },
  async load() {
    try {
      const res = await fetch('/api/onboarding/state');
      if (!res.ok) throw new Error('Не удалось загрузить настройки. Повторите попытку.');
      this.state = await res.json();
      this.renderChip();
      this.renderPanel();
      if (!this._autoOpenHandled) {
        this._autoOpenHandled = true;
        if (!this.state.completed) this.openPanel();
      }
    } catch (_e) {
      this.error = 'Не удалось загрузить настройки. Повторите попытку.';
      this.renderChip();
      this.renderPanel();
    }
  },
  renderChip() {
    const host = document.getElementById('headerStatusHost');
    if (!host) return;
    const existing = document.getElementById('onboardingChip');
    const state = this.state || { readiness_state: 'not_configured', completed: false };
    const label = this.labels[state.readiness_state] || state.readiness_state || 'Настройка Koan';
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
      overlay.innerHTML = '<div class="onboarding-panel" role="dialog" aria-modal="true" aria-labelledby="onboardingPanelTitle"><div class="onboarding-panel-head"><div><strong id="onboardingPanelTitle">Настройка Koan</strong><span id="onboardingStepPosition"></span><div class="onboarding-position" aria-hidden="true"><span></span><span></span><span></span></div></div><button type="button" id="onboardingCloseBtn">Закрыть</button></div><div id="onboardingPanelBody"></div></div>';
      document.body.appendChild(overlay);
      overlay.addEventListener('click', (event) => {
        if (event.target === overlay) this.closePanel();
      });
      document.getElementById('onboardingCloseBtn').onclick = () => this.closePanel();
      this._bindEscape();
    }
    const body = document.getElementById('onboardingPanelBody');
    if (!body) return;
    this.captureDraft();
    if (!this.state) {
      body.innerHTML = `<p role="alert">${this.attr(this.error || 'Настройки ещё не загружены')}</p><button type="button" onclick="onboardingMgr.load()">Повторить</button>`;
      return;
    }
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
      <aside class="onboarding-sidebar">
        <p class="onboarding-sidebar-title">Начнём с основ</p>
        <nav class="onboarding-wizard-nav" aria-label="Шаги настройки">
          <button type="button" class="onboarding-wizard-tab active" data-step="1" aria-controls="onboardingStep1" onclick="onboardingMgr.showWizardStep(1, true)"><span class="onboarding-step-number" aria-hidden="true">1</span><span>Мозг Koan</span></button>
          <button type="button" class="onboarding-wizard-tab" data-step="2" aria-controls="onboardingStep2" onclick="onboardingMgr.showWizardStep(2, true)"><span class="onboarding-step-number" aria-hidden="true">2</span><span>Общение</span></button>
          <button type="button" class="onboarding-wizard-tab" data-step="3" aria-controls="onboardingStep3" onclick="onboardingMgr.showWizardStep(3, true)"><span class="onboarding-step-number" aria-hidden="true">3</span><span>Первое задание</span></button>
        </nav>
        <p class="onboarding-sidebar-note">Обязательна только проверка модели. Каналы и остальные настройки можно добавить позже.</p>
      </aside>
      <div class="onboarding-content">
      <p id="onboardingError" role="alert">${this.attr(this.error)}</p>
      <div class="onboarding-readiness">${this.attr(this.labels[this.state.readiness_state] || this.state.readiness_state)}</div>
      <div class="onboarding-wizard-step" data-step="1" id="onboardingStep1" aria-labelledby="onboardingStepTitle1">
        <h2 id="onboardingStepTitle1" tabindex="-1">Мозг Koan</h2>
        <p class="onboarding-wizard-lead">Выберите провайдера и проверьте связь с выбранным сервером. Проверка не загружает модель.</p>
        <section class="onboarding-form-card">
        <div class="onboarding-fields">
          <label><span>Провайдер</span><select id="onboardingModelProvider">
            <option value="ollama" ${this.selected(model.provider, 'ollama')}>Ollama</option>
            <option value="openai_compat" ${this.selected(model.provider, 'openai_compat')}>OpenAI-совместимый</option>
          </select></label>
        </div>
        <p class="onboarding-wizard-hint">Рекомендуем <code>qwen3.5:9b</code> — она же служит визуальной (vision) моделью, поэтому одной модели хватает и для чата, и для распознавания экрана. Установка: <code>ollama pull qwen3.5:9b</code></p>
        <button type="button" class="onboarding-primary" onclick="onboardingMgr.saveModel()">Проверить</button>
        <button type="button" class="onboarding-secondary" onclick="onboardingMgr.openModelSettings()">Открыть настройки моделей</button>
        <details class="onboarding-details">
          <summary>Дополнительно</summary>
          <div class="onboarding-fields">
            <label><span>Адрес сервера</span><input id="onboardingModelBaseUrl" value="${this.attr(model.base_url || 'http://localhost:11434')}"></label>
            <label><span>Модель</span><input id="onboardingModelName" value="${this.attr(model.model || 'qwen3.5:9b')}"></label>
            <label><span>API-ключ</span><input id="onboardingModelApiKey" type="password" autocomplete="off" value=""></label>
          </div>
        </details>
        </section>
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
          <button type="button" class="onboarding-secondary" onclick="onboardingMgr.showWizardStep(2, true)">Далее →</button>
        </div>
      </div>
      <div class="onboarding-wizard-step onboarding-wizard-hidden" data-step="2" id="onboardingStep2" aria-labelledby="onboardingStepTitle2">
        <h2 id="onboardingStepTitle2" tabindex="-1">Общение</h2>
        <p class="onboarding-wizard-hint">${this.attr(this.state.stand_notice || '')}</p>
        <div id="onboardingConnectionList"></div>
        <p class="onboarding-wizard-lead">Подключите каналы, через которые Koan будет общаться. Этот шаг можно пропустить.</p>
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
          <button type="button" class="onboarding-secondary" onclick="onboardingMgr.showWizardStep(1, true)">← Назад</button>
          <button type="button" class="onboarding-secondary" onclick="onboardingMgr.showWizardStep(3, true)">Продолжить без новых подключений →</button>
        </div>
      </div>
      <div class="onboarding-wizard-step onboarding-wizard-hidden" data-step="3" id="onboardingStep3" aria-labelledby="onboardingStepTitle3">
        <h2 id="onboardingStepTitle3" tabindex="-1">Первое задание</h2>
        <p class="onboarding-wizard-lead">Введите первое задание. После завершения оно останется черновиком в чате.</p>
        <section class="onboarding-form-card">
        <div class="onboarding-fields">
          <label><span>Первое задание</span><textarea id="onboardingFirstTask" placeholder="Что вы хотите поручить Koan?"></textarea></label>
          <label class="onboarding-check"><input id="onboardingStoreLocal" type="checkbox" ${privacy.store_conversations_locally === true ? 'checked' : ''}><span>Хранить переписку локально</span></label>
          <label class="onboarding-check"><input id="onboardingShareFeedback" type="checkbox" ${privacy.share_beta_feedback ? 'checked' : ''}><span>Отправлять отзыв бета-версии</span></label>
          <label class="onboarding-check"><input id="onboardingDiagnostics" type="checkbox" ${privacy.allow_diagnostics_bundle ? 'checked' : ''}><span>Разрешить диагностический пакет</span></label>
        </div>
        <button type="button" class="onboarding-secondary" onclick="onboardingMgr.savePrivacy()">Сохранить приватность</button>
        <button type="button" class="onboarding-primary onboarding-try-btn" id="onboardingCompleteBtn" onclick="onboardingMgr.tryFirstWorkflow()">Завершить настройку и перейти к заданию</button>
        </section>
        <details class="onboarding-details onboarding-checklist"><summary>Состояние настройки</summary>
        <div class="onboarding-steps onboarding-steps-compact">
          ${steps.map((step) => `
            <div class="onboarding-step ${step.status}">
              <span>${this.attr(({model:'Модель',contours:'Контуры',data_root:'Папка данных',privacy:'Приватность',telegram:'Telegram',satellite_contacts:'Контакты телефона',email:'Почта',target_refresh:'Проверка чтения',test_send:'Проверка отправки',try_workflow:'Первое задание'})[step.key] || 'Настройка')}</span>
              <strong>${({complete:'сохранено',in_progress:'требует проверки',pending:'не настроено'})[step.status] || 'не настроено'}</strong>
            </div>`).join('')}
        </div>
        </details>
        <div class="onboarding-wizard-footer">
          <button type="button" class="onboarding-secondary" onclick="onboardingMgr.showWizardStep(2, true)">← Назад</button>
        </div>
      </div>
      </div>
    `;
    for (const [id, value] of Object.entries(this.formDraft)) {
      const field = document.getElementById(id);
      if (field) { if (field.type === 'checkbox') field.checked = value; else field.value = value; }
    }
    this.showWizardStep(this.wizardStep || 1);
    this.setBusy(this._busy);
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
  openModelSettings() {
    this.captureDraft();
    this.closePanel();
    if (typeof switchTab === 'function') switchTab('settings');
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
    if (this.state?.stand_notice) {
      this.error = this.state.stand_notice;
      this.renderPanel();
      return;
    }
    if (this._busy) return;
    this.captureDraft();
    this.error = '';
    this.setBusy(true);
    try {
      const res = await fetch('/api/onboarding/step', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ step, payload }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.ok === false) throw new Error(data.error || 'Не удалось сохранить настройки. Повторите попытку.');
      this.state = data;
      if (step === 'model' && !this.stepData('model').validated) {
        this.error = this.stepData('model').validation_error || 'Связь с провайдером не подтверждена.';
      }
      this.renderChip();
    } catch (error) {
      this.error = error.message || 'Ошибка сети. Повторите попытку.';
    } finally {
      this.setBusy(false);
      this.renderPanel();
    }
  },
  captureDraft() {
    document.querySelectorAll('#onboardingPanelBody input, #onboardingPanelBody select, #onboardingPanelBody textarea').forEach((field) => {
      if (field.id && field.type !== 'password') this.formDraft[field.id] = field.type === 'checkbox' ? field.checked : field.value;
    });
    this.firstTask = this.formDraft.onboardingFirstTask || '';
  },
  setBusy(busy) {
    this._busy = busy;
    document.querySelectorAll('#onboardingPanelBody button').forEach((button) => { button.disabled = busy; });
  },
  _bindEscape() {
    if (this._escapeHandler) return;
    this._escapeHandler = (event) => {
      const overlay = document.getElementById('onboardingOverlay');
      if (!overlay?.classList.contains('visible')) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        this.closePanel();
      }
      if (event.key === 'Tab') {
        const controls = [...overlay.querySelectorAll('button, input:not([type="hidden"]), select, textarea, summary, [tabindex="0"]')]
          .filter(el => !el.disabled && el.getClientRects().length);
        const first = controls[0], last = controls[controls.length - 1];
        const index = controls.indexOf(document.activeElement);
        if (index < 0 || (event.shiftKey ? document.activeElement === first : document.activeElement === last)) {
          event.preventDefault();
          (event.shiftKey ? last : first)?.focus();
        }
      }
    };
    document.addEventListener('keydown', this._escapeHandler);
  },
  _unbindEscape() {
    if (!this._escapeHandler) return;
    document.removeEventListener('keydown', this._escapeHandler);
    this._escapeHandler = null;
  },
  showWizardStep(step, focus = false) {
    if (![1, 2, 3].includes(step)) return;
    this.wizardStep = step;
    const root = document.getElementById('onboardingPanelBody');
    if (!root) return;
    root.querySelectorAll('.onboarding-wizard-step').forEach((el) => {
      el.classList.toggle('onboarding-wizard-hidden', String(el.dataset.step) !== String(step));
    });
    root.querySelectorAll('.onboarding-wizard-tab').forEach((btn) => {
      const active = btn.dataset.step === String(step);
      btn.classList.toggle('active', active);
      if (active) btn.setAttribute('aria-current', 'step');
      else btn.removeAttribute('aria-current');
    });
    const position = document.getElementById('onboardingStepPosition');
    if (position) position.textContent = `Шаг ${step} из 3`;
    document.querySelectorAll('.onboarding-position span').forEach((segment, index) => {
      segment.classList.toggle('active', index === step - 1);
    });
    if (step === 2 && typeof connectionMgr !== 'undefined') connectionMgr.load();
    if (focus) {
      document.getElementById(`onboardingStepTitle${step}`)?.focus({preventScroll: true});
      const content = root.querySelector('.onboarding-content');
      if (content) content.scrollTop = 0;
    }
  },
  openPanel() {
    const previous = document.activeElement;
    this.renderPanel();
    const overlay = document.getElementById('onboardingOverlay');
    if (overlay && !overlay.classList.contains('visible')) {
      this._returnFocus = previous;
      overlay.classList.add('visible');
      document.getElementById(`onboardingStepTitle${this.wizardStep}`)?.focus({preventScroll: true});
    }
    this._bindEscape();
  },
  closePanel() {
    const overlay = document.getElementById('onboardingOverlay');
    if (overlay) overlay.classList.remove('visible');
    this._unbindEscape();
    if (this._returnFocus?.isConnected) this._returnFocus.focus({preventScroll: true});
    this._returnFocus = null;
  },
  async tryFirstWorkflow() {
    if (this._busy) return;
    this.captureDraft();
    this.error = '';
    this.setBusy(true);
    try {
      const res = await fetch('/api/onboarding/complete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.ok !== true || data.completed !== true) throw new Error(data.error || 'Сначала проверьте выбранный провайдер модели. Затем повторите завершение.');
      this.state = data;
      this.renderChip();
      const input = document.getElementById('input');
      if (input) {
        const task = this.firstTask.trim();
        if (task) input.value = input.value.trim() ? `${input.value}\n\n${task}` : task;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        if (typeof autoResize === 'function') autoResize(input);
      }
      this.closePanel();
      input?.focus();
    } catch (error) {
      this.error = error.message || 'Ошибка сети. Повторите попытку.';
      this.renderPanel();
    } finally { this.setBusy(false); }
  },
};
