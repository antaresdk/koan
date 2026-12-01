// ═══════════════════════════════════════════════════
//  Settings Manager — model selection & provider management
// ═══════════════════════════════════════════════════
function _getFallbackModeCatalog() {
  const component = typeof getUiModeCatalogConfig === 'function'
    ? getUiModeCatalogConfig()
    : (typeof getUiComponentConfig === 'function' ? getUiComponentConfig('mode_catalog') : null);
  if (Array.isArray(component?.modes) && component.modes.length) {
    return component.modes.map(m => ({
      id: m.id, label: m.label.replace(/[\u{1f000}-\u{1faff}\u2600-\u27bf\ufe0f]/gu, '').trim(), icon: '', category: m.category || '',
    }));
  }
  return [];
}

function _getSettingsUiConfig() {
  return typeof getUiSettingsConfig === 'function'
    ? (getUiSettingsConfig() || {})
    : {};
}

function _settingsUiPath(path) {
  return path.split('.').reduce((acc, key) => (
    acc && typeof acc === 'object' ? acc[key] : undefined
  ), _getSettingsUiConfig());
}

function _settingsUiText(path, fallback) {
  const value = _settingsUiPath(path);
  return value == null || value === '' ? fallback : value;
}

function _settingsUiFmt(path, fallback, vars = {}) {
  const template = _settingsUiText(path, fallback);
  if (typeof template !== 'string') return template;
  return template.replace(/\{(\w+)\}/g, (_, key) => (
    vars[key] == null ? '' : String(vars[key])
  ));
}

function _settingsProviderIcon(provider) {
  const kind = provider === 'ollama' ? 'ollama' : 'cloud';
  const fallback = provider === 'ollama' ? '' : '';
  return _settingsUiIcon(`providers.icon_map.${kind}`, fallback);
}

/** Облака, которые показываем в простых настройках даже без сохранённых профилей. */
const _FEATURED_CLOUD_PROVIDERS = ['openrouter'];
const _ALL_CLOUD_PROVIDERS = [
  'openrouter', 'openai', 'xai', 'groq', 'together', 'deepseek',
  'mistral', 'yandex', 'alibaba', 'github',
];

function _settingsUiError(message) {
  return _settingsUiFmt('errors.generic_prefix', 'Ошибка: {message}', {message});
}

function _settingsUiIcon(path, fallback) {
  const value = _settingsUiPath(path);
  return value == null || value === '' ? fallback : value;
}

function _settingsUiControlSvg(path, fallback) {
  const iconName = _settingsUiText(path, fallback);
  if (typeof _controlIconSvg !== 'function') return '';
  return _controlIconSvg(iconName) || _controlIconSvg(fallback) || '';
}

function _settingsGroupLabel(group) {
  const mapping = {
    consciousness: _settingsUiText('sections.group_consciousness', 'Сознание (чат)'),
    subconscious: _settingsUiText('sections.group_subconscious', 'Подсознание (фоновые режимы)'),
    special: _settingsUiText('sections.group_special', 'Специальные режимы'),
  };
  return mapping[group] || group;
}

const settingsMgr = {
  activeSection: 'simple',
  credentialKeyState: null,
  profiles: {},        // profile_key → profile data
  modeModels: {},      // mode → profile_key
  modeDetails: {},     // mode → {effective_model, effective_source, group}
  groupModels: {},     // group_name → profile_key | "pool:name"
  defaultModel: '',
  activeProfile: '',   // active main model profile key
  ollamaModels: [],    // local ollama models [{name, size, family, parameter_size}]
  locked: false,
  autoRebalance: false,
  showResourceLearnActivity: true,
  showDeveloperTools: false,
  copilotModes: {},    // mode → true/false (Copilot routing)
  pools: {},           // pool_name → {models: [...], index: N}
  poolAssignments: {}, // mode → pool_name (derived from mode_models with pool: prefix)
  vectorConfig: {},    // embed_provider, embed_model, embed_base_url, embed_api_key, status
  worldFactMigration: {},
  graphModelPolicy: {},
  graphModelSaving: false,
  graphRecognitionDevModel: 'settings',
  graphRecognitionDevModelOptions: {},
  graphRecognitionDevSaving: false,

  // All assignable modes
  ALL_MODES: _getFallbackModeCatalog(),

  async load() {
    const panel = document.getElementById('settingsPanel');
    if (panel && !Object.keys(this.profiles).length) {
      panel.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span> ${_settingsUiText('loading.panel', 'Загрузка...')}</div>`;
    }
    try {
      const [mmRes, profRes, ollamaRes, poolsRes, vecRes, sttRes, wfRes, graphRes] = await Promise.all([
        fetch('/api/mode_models').then(r => r.json()),
        fetch('/api/model/profiles').then(r => r.json()),
        fetch('/api/ollama/models').then(r => r.json()),
        fetch('/api/model_pools').then(r => r.json()).catch(() => ({})),
        fetch('/api/vector_config').then(r => r.json()).catch(() => ({})),
        fetch('/api/stt_config').then(r => r.json()).catch(() => ({})),
        fetch('/api/world-facts/identity_migration_preview').then(r => r.json()).catch(() => ({})),
        fetch('/api/graph_model_policy').then(r => r.ok ? r.json() : {}).catch(() => ({})),
      ]);
      this.modeModels = mmRes.mode_models || {};
      this.modeDetails = mmRes.modes || {};
      this.groupModels = mmRes.group_models || {};
      this.defaultModel = mmRes.default_model || profRes.model || '';
      this.activeProfile = profRes.active_profile || '';
      this.locked = mmRes.mode_models_locked || false;
      this.autoRebalance = mmRes.auto_rebalance || false;
      this.showResourceLearnActivity = mmRes.show_resource_learn_activity !== false;
      this.showDeveloperTools = mmRes.show_developer_tools === true;
      this.graphRecognitionDevModel = mmRes.graph_recognition_dev_model || 'settings';
      this.graphRecognitionDevModelOptions = mmRes.graph_recognition_dev_model_options || {};
      this.copilotModes = mmRes.copilot_modes || {};
      this.profiles = profRes.profiles || {};
      this.ollamaModels = ollamaRes.models || [];
      this.pools = poolsRes.pools || {};
      this.poolAssignments = poolsRes.mode_pool_assignments || {};
      this.vectorConfig = vecRes || {};
      this.sttConfig = sttRes || {};
      this.worldFactMigration = wfRes || {};
      this.graphModelPolicy = graphRes || {};
      this.ALL_MODES = _getFallbackModeCatalog();
      this.render();
    } catch(e) {
      console.error('settingsMgr.load', e);
      if (panel) panel.innerHTML = `<div class="mgr-empty">${_settingsUiText('errors.load', 'Ошибка загрузки настроек')}</div>`;
    }
  },

  _graphModelPolicyHtml() {
    const state = this.graphModelPolicy || {};
    const available = state.identity_available === true;
    const forced = this.showDeveloperTools ? this.graphRecognitionDevModel : 'settings';
    const routingHint = forced === 'ollama_qwen'
      ? 'Выбрана локальная Qwen для графа. Если она недоступна, модельное распознавание не запускается; структурный граф продолжает работать.'
      : forced === 'deepseek_1017'
        ? 'Выбран DeepSeek для графа. Локальная Qwen не используется как запасной маршрут; структурный граф продолжает работать.'
        : forced !== 'settings'
          ? 'Выбран указанный локальный профиль распознавания графа. Если он недоступен, другой провайдер автоматически не вызывается; структурный граф продолжает работать.'
          : 'Используются общие настройки модели графа: настроенный локальный профиль, затем разрешённый облачный профиль при недоступной локальной модели. Структурный граф работает без модели.';
    const labels = {unknown: 'Решение ещё не принято', granted: 'Разрешено на этом компьютере',
      denied: 'Отказано на этом компьютере', revoked: 'Разрешение отозвано на этом компьютере'};
    const consent = labels[state.consent] || labels.unknown;
    const disabled = !available || this.graphModelSaving ? 'disabled' : '';
    // Owner rule: an external graph model is allowed but discouraged; the hint never blocks it.
    const external = forced === 'deepseek_1017' || (state.consent === 'granted' && state.enabled === true);
    const externalHint = external
      ? `<p class="settings-hint" data-graph-external-hint role="note">Обрабатывать граф ресурсов внешней моделью нежелательно:
          картинки и описания окон уходят за пределы этого компьютера. Лучше локальная vision-модель.</p>`
      : '';
    return `<div class="settings-section" data-settings-block="graph-model">
      <div class="settings-section-body">
        <h3>Распознавание графа</h3>
        ${this._graphRecognitionDevHtml()}
        <p class="settings-hint">${esc(routingHint)}</p>
        ${externalHint}
        <p class="settings-hint">Разрешить DeepSeek распознавать граф на этом компьютере.
          В DeepSeek будут отправляться картинки и описания окон.
          Вызовы платные и ограничены лимитами. Разрешение можно отключить здесь.</p>
        <p role="status">${esc(available ? consent : 'Локальное состояние или identity компьютера недоступны. DeepSeek для графа заблокирован.')}</p>
        <div class="settings-actions-update">
          ${state.consent !== 'granted' ? `<button type="button" class="btn" ${disabled}
            onclick="settingsMgr.setGraphModelPolicy({consent:'granted'})">Разрешить на этом компьютере</button>
          <button type="button" class="btn" ${disabled}
            onclick="settingsMgr.setGraphModelPolicy({consent:'denied'})">Не разрешать</button>` : `<button type="button" class="btn" ${disabled}
            onclick="settingsMgr.setGraphModelPolicy({consent:'revoked'})">Отозвать разрешение</button>`}
        </div>
        <label class="settings-toggle">
          <input id="graphDeepSeekEnabled" type="checkbox" ${state.enabled === true ? 'checked' : ''}
            ${disabled || (state.consent !== 'granted' && state.enabled !== true ? 'disabled' : '')}
            onchange="settingsMgr.setGraphModelPolicy({enabled:this.checked})">
          <span>DeepSeek для графа</span>
        </label>
        <p class="settings-hint">Выключение сразу запрещает новые облачные отправки.
          Уже отправленный запрос нельзя отозвать; его ответ после выключения не применяется к графу.
          ${forced === 'deepseek_1017' ? 'Структурный проход продолжает работать.' : 'Локальная Qwen и структурный проход продолжают работать.'}</p>
        <p class="settings-hint">Проба выбранной модели здесь не запускалась и не проверялась.
          До успешной пробы на 13 примерах результаты модели не применяются к графу.
          Разрешение и выключатель сохраняются отдельно; перед отправкой проверяются оба.</p>
      </div>
    </div>`;
  },

  _graphRecognitionDevHtml() {
    if (!this.showDeveloperTools) return '';
    const selected = this.graphRecognitionDevModel;
    const option = this.graphRecognitionDevModelOptions?.[selected];
    const names = {settings: 'По обычным настройкам', ollama_qwen: 'Ollama · Qwen',
      deepseek_1017: 'DeepSeek V4.1 Flash 1017',
      local_vision_api: 'LM Studio / llama.cpp · локальный API'};
    for (const [key, item] of Object.entries(this.graphRecognitionDevModelOptions || {})) {
      if (!names[key]) names[key] = `Профиль: ${item.profile_key || key}`;
    }
    if (!names[selected]) names[selected] = `Сохранённый выбор: ${selected}`;
    let status = 'Состояние выбранной модели пока недоступно.';
    if (selected === 'settings') {
      status = 'Используются обычные правила выбора модели графа.';
    } else if (option) {
      const model = option.model ? `Модель: ${option.model}. ` : 'Модель не определена. ';
      const profile = option.source === 'preset'
        ? `Временный профиль разработчика${option.profile_key ? `: ${option.profile_key}` : ''}. `
        : option.profile_key ? `Профиль: ${option.profile_key}. ` : 'Профиль не настроен. ';
      const reasonLabels = {profile_not_configured: 'профиль не настроен',
        config_invalid: 'профиль не настроен или несовместим с распознаванием изображений',
        ambiguous_profile: 'найдено несколько подходящих профилей',
        local_not_loaded: 'локальная модель не загружена',
        cloud_consent_required: 'нет разрешения на облачный вызов'};
      const reason = option.reason ? `Состояние: ${reasonLabels[option.reason] || option.reason}. `
        : option.available === false ? 'Состояние: профиль недоступен. '
          : 'Настройки профиля найдены; соединение и модель здесь не проверялись. ';
      status = `${model}${profile}${reason}Выбор не подтверждает доступность, разрешение или успешную пробу.`;
    }
    return `<div class="settings-flag-row" data-settings-block="graph-dev-model">
      <label for="graphRecognitionDevModel">Модель распознавания графа (разработчик)</label>
      <select id="graphRecognitionDevModel" ${this.graphRecognitionDevSaving ? 'disabled' : ''}
        onchange="settingsMgr.setGraphRecognitionDevModel(this.value)">
        ${Object.entries(names).map(([key, label]) =>
          `<option value="${esc(key)}" ${selected === key ? 'selected' : ''}>${esc(label)}</option>`).join('')}
      </select>
      <p class="settings-hint" role="status">${esc(status)}</p>
      ${selected === 'deepseek_1017' ? '<p class="settings-hint">API-идентификатор deepseek-flash может перейти на другую версию у провайдера.</p>' : ''}
    </div>`;
  },

  async setGraphRecognitionDevModel(value) {
    if (!this.showDeveloperTools || this.graphRecognitionDevSaving ||
        !Object.hasOwn(this.graphRecognitionDevModelOptions || {}, value)) return;
    this.graphRecognitionDevSaving = true;
    const redraw = () => {
      const block = document.querySelector('[data-settings-block="graph-model"]');
      if (block) block.outerHTML = this._graphModelPolicyHtml();
    };
    redraw();
    try {
      const response = await fetch('/api/mode_models', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({graph_recognition_dev_model: value}),
      });
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.error || 'Не удалось сохранить выбор модели');
      this.graphRecognitionDevModel = data.graph_recognition_dev_model;
      showToast('Модель распознавания графа сохранена', 'success');
    } catch (error) {
      showToast('Не удалось сохранить выбор модели распознавания графа', 'error');
    } finally {
      this.graphRecognitionDevSaving = false;
      redraw();
    }
  },

  async setGraphModelPolicy(action) {
    if (this.graphModelSaving || this.graphModelPolicy?.identity_available !== true) return;
    this.graphModelSaving = true;
    const redraw = () => {
      const block = document.querySelector('[data-settings-block="graph-model"]');
      if (block) block.outerHTML = this._graphModelPolicyHtml();
    };
    redraw();
    try {
      const response = await fetch('/api/graph_model_policy', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(action),
      });
      const data = await response.json();
      if (!response.ok || data.error) throw new Error('Не удалось сохранить решение для этого компьютера');
      this.graphModelPolicy = data;
      showToast('Настройки распознавания графа сохранены', 'success');
    } catch (error) {
      // A lost reply may follow a committed write; read state before offering another action.
      this.graphModelPolicy = {};
      try {
        const response = await fetch('/api/graph_model_policy');
        if (response.ok) this.graphModelPolicy = await response.json();
      } catch (_) { /* fail closed until settings are reopened */ }
      showToast('Не удалось сохранить решение для этого компьютера', 'error');
    } finally {
      this.graphModelSaving = false;
      redraw();
    }
  },

  _getAvailableModels() {
    // Build unified list: default + profiles + ollama local
    const models = [];
    const seen = new Set();

    // Default model (always first)
    if (this.defaultModel) {
      models.push({
        key: '',
        label: _settingsUiFmt('models.default_option', '{model} (по умолч.)', {model: this.defaultModel}),
        provider: 'default',
      });
      seen.add('');
    }

    // Copilot (VS Code) — routes to Copilot via MCP
    models.push({
      key: 'copilot',
      label: _settingsUiText('models.copilot_option', 'Copilot (VS Code)'),
      provider: 'copilot',
    });
    seen.add('copilot');

    // Pools (round-robin)
    for (const [name, pool] of Object.entries(this.pools || {})) {
      const pkey = `pool:${name}`;
      const count = (pool.models || pool.models_info || []).length;
      models.push({
        key: pkey,
        label: _settingsUiFmt('models.pool_option', 'Пул: {name} ({count} мод.)', {name, count}),
        provider: 'pool',
      });
      seen.add(pkey);
    }

    // Profile models
    for (const [key, p] of Object.entries(this.profiles)) {
      if (seen.has(key)) continue;
      seen.add(key);
      const prov = p.cloud_name || p.provider || 'ollama';
      const provLabel = _settingsProviderIcon(prov);
      const modelId = p.model || key;
      const costTag = (prov !== 'ollama' && !modelId.endsWith(':free')) ? ' ' : '';
      models.push({key, label: `${provLabel} ${modelId}${costTag}`, provider: prov});
    }

    // Ollama local models not yet in profiles
    for (const m of this.ollamaModels) {
      if (seen.has(m.name)) continue;
      seen.add(m.name);
      const sizeGB = m.size ? (m.size / 1e9).toFixed(1) + 'G' : '';
      models.push({
        key: m.name,
        label: _settingsUiFmt('models.local_option', '{name} {size}', {name: m.name, size: sizeGB}),
        provider: 'ollama',
      });
    }

    // Recommended vision-capable default. Surface qwen3.5:9b even when it is not
    // yet installed, so it can be picked as the visual model (e.g. for vision_llm).
    // It doubles as the default chat model. Install: ollama pull qwen3.5:9b
    const RECOMMENDED_VISION_MODEL = 'qwen3.5:9b';
    if (!seen.has(RECOMMENDED_VISION_MODEL)) {
      seen.add(RECOMMENDED_VISION_MODEL);
      models.push({
        key: RECOMMENDED_VISION_MODEL,
        label: _settingsUiFmt('models.recommended_vision_option', '{model} (рекоменд., vision)', {model: RECOMMENDED_VISION_MODEL}),
        provider: 'ollama',
      });
    }

    return models;
  },

  render() {
    const panel = document.getElementById('settingsPanel');
    if (!panel) return;

    const models = this._getAvailableModels();
    const refreshTitle = _settingsUiText('common.refresh_title', 'Обновить');
    const addModelTitle = _settingsUiText('common.add_model_title', 'Добавить модель');
    const deleteTitle = _settingsUiText('common.delete_title', 'Удалить');
    const editPoolTitle = _settingsUiText('common.edit_pool_title', 'Редактировать пул');
    const deletePoolTitle = _settingsUiText('common.delete_pool_title', 'Удалить пул');
    const sectionChevron = _settingsUiIcon('common.control_icons.section_expand', '▾');
    const refreshButtonIcon = _settingsUiControlSvg('common.button_icons.refresh', 'refresh');
    const addModelButtonIcon = _settingsUiControlSvg('common.button_icons.add_model', 'plus');
    const editIcon = _settingsUiIcon('common.action_icons.edit', 'Изменить');
    const deleteIcon = _settingsUiIcon('common.action_icons.delete', '×');
    const poolCardIcon = _settingsUiIcon('pools.card_icon', '');
    const devCfg = typeof getUiDeveloperToolsConfig === 'function' ? getUiDeveloperToolsConfig() : {};
    const devLocale = typeof getActiveUiLocale === 'function' ? getActiveUiLocale() : 'ru';
    const devLabel = (devCfg.settings_label_i18n && devCfg.settings_label_i18n[devLocale])
      || devCfg.settings_label
      || _settingsUiText('sections.developer_tools', 'Расширенный режим (вкладки для разработчика)');
    const devHint = (devCfg.settings_hint_i18n && devCfg.settings_hint_i18n[devLocale])
      || 'Показывает вкладки: Стеки, Сущности, Граф ресурсов, Модули, Соединения и Ядро.';
    let html = '';

    html += `<div class="settings-section settings-section-top" data-settings-block="developer">
      <div class="settings-section-body">
        <div class="settings-flag-row">
          <label class="settings-toggle">
            <input type="checkbox" ${this.showDeveloperTools ? 'checked' : ''} onchange="settingsMgr.setFlag('show_developer_tools', this.checked)">
            <span>${esc(devLabel)}</span>
          </label>
        </div>
        <div class="settings-hint">${esc(devHint)}</div>
      </div>
    </div>`;

    // ── Простой режим: основная модель ──
    html += `<div class="settings-section settings-section-simple" data-settings-block="basic">
      <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
        <span>${_settingsUiText('sections.main_model', 'Основная модель (по умолчанию)')}</span><span class="settings-chevron">${esc(sectionChevron)}</span>
      </div>
      <div class="settings-section-body">
        <div class="main-model-row"><label for="mainModelSelect">${esc(_settingsUiText('page.answer_model', 'Кто отвечает'))}</label>
          <select class="main-model-select" id="mainModelSelect" onchange="settingsMgr.switchMainModel(this.value)">
            ${models.map(m => {
              const isActive = m.key === 'copilot' ? this._isAllCopilot()
                : (m.key === this.activeProfile || (!m.key && !this.activeProfile)) && !this._isAllCopilot();
              return `<option value="${esc(m.key)}" ${isActive ? 'selected' : ''}>${esc(m.label)}</option>`;
            }).join('')}
          </select>
        </div>
        <div class="settings-hint">${_settingsUiText('sections.main_model_hint', 'Модель по умолчанию для режимов без индивидуальной настройки. Чат и каждый фоновый режим можно настроить отдельно ниже.')}</div>
        <div class="settings-cloud-quick">
          <button type="button" class="btn btn-sm" onclick="settingsMgr.showAddProvider('openrouter')">${esc(_settingsUiText('providers.connect_openrouter', 'Подключить OpenRouter'))}</button>
          <button type="button" class="btn btn-sm btn-ghost" onclick="settingsMgr.showAddProvider()">${esc(_settingsUiText('providers.add_provider_button', '+ Добавить провайдер'))}</button>
        </div>
        <div class="settings-hint">${_settingsUiText('providers.cloud_quick_hint', 'Облачные модели (OpenRouter и др.) добавляются через API-ключ; после сохранения появятся в списке выше.')}</div>
        <div class="settings-lang-row">
          <label class="settings-lang-label" for="uiLanguageSelect">${_settingsUiText('sections.ui_language', 'Язык интерфейса')}</label>
          <select class="settings-lang-select" id="uiLanguageSelect" onchange="settingsMgr.setUiLanguage(this.value)">
            <option value="en" ${(typeof getActiveUiLocale === 'function' ? getActiveUiLocale() : 'ru') === 'en' ? 'selected' : ''}>Английский</option>
            <option value="ru" ${(typeof getActiveUiLocale === 'function' ? getActiveUiLocale() : 'ru') === 'ru' ? 'selected' : ''}>Русский</option>
            <option value="zh" ${(typeof getActiveUiLocale === 'function' ? getActiveUiLocale() : 'ru') === 'zh' ? 'selected' : ''}>Китайский</option>
            <option value="ar" ${(typeof getActiveUiLocale === 'function' ? getActiveUiLocale() : 'ru') === 'ar' ? 'selected' : ''}>Арабский</option>
          </select>
        </div>
        <div class="settings-hint">${_settingsUiText('sections.ui_language_hint', 'Меняет подписи интерфейса и язык ответов Koan. ')}</div>
      </div>
    </div>`;

    html += this._graphModelPolicyHtml();

    // ── Section 1: Providers ──
    html += `<div class="settings-section collapsed" data-settings-block="providers">
      <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
        <span>${_settingsUiText('sections.providers', 'Провайдеры')}</span><span class="settings-chevron">${esc(sectionChevron)}</span>
      </div>
      <div class="settings-section-body">`;

    // Ollama local
    html += `<div class="provider-card">
      <div class="provider-header">
        <span class="provider-dot ok"></span>
        <span class="provider-name">${_settingsUiText('providers.local_name', 'Ollama (локальный)')}</span>
        <span class="provider-status ${this.ollamaModels.length ? 'ok' : 'err'}">${this.ollamaModels.length ? _settingsUiFmt('providers.models_count', '{count} моделей', {count: this.ollamaModels.length}) : _settingsUiText('providers.unavailable', 'недоступен')}</span>
        <button class="mgr-btn" onclick="settingsMgr.refreshOllama()" title="${esc(refreshTitle)}">${refreshButtonIcon}</button>
      </div>`;
    if (this.ollamaModels.length) {
      html += '<div class="provider-models">';
      for (const m of this.ollamaModels) {
        const sizeGB = m.size ? (m.size / 1e9).toFixed(1) + 'G' : '';
        const family = m.family ? `<span class="model-family">${esc(m.family)}</span>` : '';
        html += `<div class="model-chip"><span class="provider-dot ok"></span> ${esc(m.name)} <span class="model-size">${sizeGB}</span> ${family}</div>`;
      }
      html += '</div>';
    }
    html += '</div>';

    // Cloud profiles grouped by cloud_name
    const cloudGroups = {};
    for (const [key, p] of Object.entries(this.profiles)) {
      if (p.provider === 'ollama' || !p.cloud_name) continue;
      const cn = p.cloud_name;
      if (!cloudGroups[cn]) cloudGroups[cn] = [];
      cloudGroups[cn].push({key, ...p});
    }

    for (const [cloudName, items] of Object.entries(cloudGroups)) {
      html += `<div class="provider-card">
        <div class="provider-header">
          <span class="provider-dot cloud"></span>
          <span class="provider-name">${esc(cloudName)}</span>
          <span class="provider-status ok">${_settingsUiFmt('providers.models_count', '{count} моделей', {count: items.length})}</span>
          <button class="mgr-btn" onclick="settingsMgr.showAddCloud('${esc(cloudName)}')" title="${esc(addModelTitle)}">${addModelButtonIcon}</button>
        </div>
        <div class="provider-models">`;
      for (const item of items) {
        html += `<div class="model-chip cloud-chip">
          ${esc(item.model || item.key)}
          <button class="chip-del" onclick="event.stopPropagation();settingsMgr.deleteProfile('${esc(item.key)}')" title="${esc(deleteTitle)}">${esc(deleteIcon)}</button>
        </div>`;
      }
      html += '</div></div>';
    }

    for (const cloudName of _FEATURED_CLOUD_PROVIDERS) {
      if (cloudGroups[cloudName]) continue;
      html += `<div class="provider-card provider-card-disconnected">
        <div class="provider-header">
          <span class="provider-dot"></span>
          <span class="provider-name">${esc(cloudName)}</span>
          <span class="provider-status">${esc(_settingsUiText('providers.not_connected', 'не подключён'))}</span>
          <button type="button" class="btn btn-xs" onclick="settingsMgr.showAddProvider('${esc(cloudName)}')">${esc(_settingsUiText('providers.connect_button', 'Подключить'))}</button>
        </div>
      </div>`;
    }

    // Add provider button
    html += `<button class="btn settings-add-btn" onclick="settingsMgr.showAddProvider()">${_settingsUiText('providers.add_provider_button', '+ Добавить провайдер')}</button>`;
    html += '</div></div>';

    // ── Section 2.5: Action Groups (Φ6) ──
    // Группы действий — сознание/подсознание.
    // Приоритет резолва: per-action > group > global default.
    // Первая опция — явная «↑ Из общего выбора (model)» с пустым ключом
    // (key=''), которая заведомо отличается от прямого выбора той же модели
    // под именем — иначе пользователю не видно разницы между «наследовать»
    // и «зафиксировать».
    const _groupOpts = (cur) => {
      const inheritLabel = _settingsUiFmt(
        'inheritance.group_inherit_option',
        '↑ Из общего выбора ({model})',
        {model: this.defaultModel || '—'},
      );
      let html = `<option value="" ${!cur ? 'selected' : ''}>${esc(inheritLabel)}</option>`;
      for (const m of models) {
        // Пропускаем «default» опцию из общего списка — её роль выполняет
        // явная «↑ Из общего выбора» выше.
        if (!m.key) continue;
        html += `<option value="${esc(m.key)}" ${m.key === cur ? 'selected' : ''}>${esc(m.label)}</option>`;
      }
      return html;
    };
    const consc = this.groupModels['consciousness'] || '';
    const subc  = this.groupModels['subconscious'] || '';
    html += `<div class="settings-section" data-settings-block="groups">
      <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
        <span>${_settingsUiText('sections.groups', 'Группы действий')}</span><span class="settings-chevron">${esc(sectionChevron)}</span>
      </div>
      <div class="settings-section-body">
        <div class="settings-hint-spaced settings-hint">
          ${_settingsUiText('sections.groups_hint', 'Групповая модель применяется ко всем режимам группы, у которых нет индивидуальной настройки. Пустое значение — использовать глобальный дефолт.')}
        </div>
        <div class="mode-model-row">
          <span class="mode-label-text">${_settingsGroupLabel('consciousness')}</span>
          <select class="mode-model-select"
            onchange="settingsMgr.setGroupModel('consciousness', this.value)">
            ${_groupOpts(consc)}
          </select>
        </div>
        <div class="mode-model-row">
          <span class="mode-label-text">${_settingsGroupLabel('subconscious')}</span>
          <select class="mode-model-select"
            onchange="settingsMgr.setGroupModel('subconscious', this.value)">
            ${_groupOpts(subc)}
          </select>
        </div>
      </div>
    </div>`;

    // ── Section 3: Mode Model Assignments ──
    html += `<div class="settings-section" data-settings-block="modes">
      <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
        <span>${_settingsUiText('sections.mode_models', 'Модели по режимам')}</span><span class="settings-chevron">${esc(sectionChevron)}</span>
      </div>
      <div class="settings-section-body">`;

    // Lock toggle
    html += `<div class="settings-flag-row">
      <label class="settings-toggle">
        <input type="checkbox" ${this.locked ? 'checked' : ''} onchange="settingsMgr.setFlag('mode_models_locked', this.checked)">
        <span>${_settingsUiText('sections.mode_lock', 'Заблокировать (авто-изменения запрещены)')}</span>
      </label>
    </div>`;

    html += `<div class="settings-flag-row" data-settings-basic="activity">
      <label class="settings-toggle">
        <input type="checkbox" ${this.showResourceLearnActivity !== false ? 'checked' : ''} onchange="settingsMgr.setFlag('show_resource_learn_activity', this.checked)">
        <span>${_settingsUiText('sections.resource_learn_activity', 'Показывать изучение ресурсов в ленте')}</span>
      </label>
    </div>`;

    // Mode assignments
    for (const mode of this.ALL_MODES) {
      // If copilot routing is on for this mode, show "copilot" as selected
      // Pool assignments: mode_models contains "pool:name" — pass as-is to match dropdown key
      const rawProfile = this.modeModels[mode.id] || '';
      const currentProfile = (this.copilotModes || {})[mode.id] ? 'copilot' : rawProfile;
      const isVoiceStub = mode.id === 'voice_llm';
      const det = (this.modeDetails || {})[mode.id] || {};
      const eff = det.effective_source || '';
      // Подсказка, когда модель наследуется от группы/дефолта.
      let inheritHint = '';
      if (!rawProfile && eff && eff !== 'per_action') {
        const effModel = det.effective_model || '';
        if (eff.startsWith('group:')) {
          const grp = eff.slice(6);
          const grpLabel = _settingsUiText(`inheritance.group_names.${grp}`, grp);
          inheritHint = ` <span class="mode-inherit-hint" title="${esc(_settingsUiFmt('inheritance.from_group_title', 'Наследуется от группы {group}: {model}', {group: grpLabel, model: effModel}))}">${esc(_settingsUiFmt('inheritance.from_group_chip', '← {group}', {group: grpLabel}))}</span>`;
        } else if (eff === 'default' && effModel) {
          inheritHint = ` <span class="mode-inherit-hint" title="${esc(_settingsUiFmt('inheritance.from_default_title', 'Глобальный дефолт: {model}', {model: effModel}))}">${esc(_settingsUiText('inheritance.from_default_chip', '← дефолт'))}</span>`;
        }
      }

      html += `<div class="mode-model-row${isVoiceStub ? ' disabled' : ''}">
        <span class="mode-label-text">${mode.label}${inheritHint}</span>
        <select class="mode-model-select" data-mode="${mode.id}"
          onchange="settingsMgr.setModeModel('${mode.id}', this.value)"
          ${isVoiceStub ? 'disabled' : ''}>
          ${(() => {
            // Первая опция — явное «↑ Из …» (key='', означает «не оверрайдить»).
            // Метка показывает реальный источник наследования и текущую
            // модель, поэтому пользователю всегда видно куда уйдёт значение
            // если он не выберет конкретную модель.
            const effModel = det.effective_model || this.defaultModel || '—';
            let inheritLabel;
            if (eff && eff.startsWith('group:')) {
              const grpLabel = _settingsUiText(`inheritance.group_names.${eff.slice(6)}`, eff.slice(6));
              inheritLabel = _settingsUiFmt(
                'inheritance.mode_inherit_group_option',
                '↑ Из группы {group} ({model})',
                {group: grpLabel, model: effModel},
              );
            } else {
              inheritLabel = _settingsUiFmt(
                'inheritance.mode_inherit_default_option',
                '↑ Из общего выбора ({model})',
                {model: effModel},
              );
            }
            const isInherit = !currentProfile;
            let opts = `<option value="" ${isInherit ? 'selected' : ''}>${esc(inheritLabel)}</option>`;
            for (const m of models) {
              if (!m.key) continue; // skip default — заменён явной inherit-опцией выше
              opts += `<option value="${esc(m.key)}" ${m.key === currentProfile ? 'selected' : ''}>${esc(m.label)}</option>`;
            }
            return opts;
          })()}
        </select>
      </div>`;
    }

    html += '</div></div>';

    // ── Section 3.5: Pool Management ──
    const poolCount = Object.keys(this.pools || {}).length;
    html += `<div class="settings-section${poolCount ? '' : ' collapsed'}" data-settings-block="pools">
      <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
        <span>${_settingsUiText('sections.pools', 'Пулы моделей')}${poolCount ? ` (${poolCount})` : ''}</span><span class="settings-chevron">${esc(sectionChevron)}</span>
      </div>
      <div class="settings-section-body">
        <div class="settings-hint-spaced settings-hint">
          ${_settingsUiText('sections.pools_hint', 'Пул — группа моделей, используемых по кругу (round-robin). Если одна модель тормозит, следующее действие использует другую.')}
        </div>`;

    // Existing pools
    for (const [name, pool] of Object.entries(this.pools || {})) {
      const models = pool.models || [];
      const mt = pool.model_timeouts || {};
      const idx = pool.index || 0;
      const timeout = pool.timeout || 45;
      const assignedModes = Object.entries(this.poolAssignments || {})
        .filter(([_, pn]) => pn === name).map(([m]) => m);
      const modelsHtml = models.map(m => {
        const t = mt[m];
        return `<span class="pool-model-tag">${esc(m)}${t ? ` <em>${t}s</em>` : ''}</span>`;
      }).join(' ');
      html += `<div class="pool-card">
        <div class="pool-header">
          <strong>${esc(poolCardIcon)} ${esc(name)}</strong>
          <span class="pool-meta">${_settingsUiFmt('pools.meta', '{count} мод. · {timeout}s · idx {index}', {count: models.length, timeout, index: idx})}</span>
          <button class="btn btn-xs" onclick="settingsMgr.editPool('${esc(name)}')" title="${esc(editPoolTitle)}">${esc(editIcon)}</button>
          <button class="chip-del" onclick="settingsMgr.deletePool('${esc(name)}')" title="${esc(deletePoolTitle)}">${esc(deleteIcon)}</button>
        </div>
        <div class="pool-models">${modelsHtml}</div>
        ${assignedModes.length ? `<div class="pool-assigned">${_settingsUiText('pools.assigned_prefix', '→')} ${assignedModes.join(', ')}</div>` : ''}
      </div>`;
    }

    // Add pool button
    html += `<div class="settings-actions-compact">
      <button class="btn settings-add-btn" onclick="settingsMgr.showAddPool()">${_settingsUiText('pools.create_button', '+ Создать пул')}</button>
      ${poolCount ? `<button class="btn settings-add-btn" onclick="settingsMgr.validatePools()" title="${esc(_settingsUiText('pools.validate_button_title', 'Проверить доступность моделей в пулах'))}">${_settingsUiText('pools.validate_button', 'Проверить')}</button>` : ''}
    </div>`;
    html += '</div></div>';

    // ── Section 4: Copilot Routing ──
    const cpModes = this.copilotModes || {};
    const cpCount = Object.values(cpModes).filter(Boolean).length;
    html += `<div class="settings-section${cpCount ? '' : ' collapsed'}" data-settings-block="copilot">
      <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
        <span>${_settingsUiText('sections.copilot', 'Маршрутизация Copilot')}${cpCount ? ` (${cpCount})` : ''}</span><span class="settings-chevron">${esc(sectionChevron)}</span>
      </div>
      <div class="settings-section-body">
        <div class="settings-hint-spaced settings-hint">
          ${_settingsUiText('sections.copilot_hint', 'Включённые режимы ставятся в очередь для Copilot (VS Code MCP) вместо выполнения собственной LLM.<br>Copilot забирает задания через <code>koan_copilot_queue</code>.')}
        </div>`;

    // Per-mode copilot toggles (skip voice_llm, vision_llm — they're not background modes)
    const copilotableModes = this.ALL_MODES.filter(m => !['voice_llm','vision_llm','rebalance'].includes(m.id));
    for (const mode of copilotableModes) {
      const checked = cpModes[mode.id] ? 'checked' : '';
      html += `<div class="settings-flag-row copilot-mode-row">
        <label class="settings-toggle">
          <input type="checkbox" ${checked} onchange="settingsMgr.setCopilotMode('${mode.id}', this.checked)">
          <span>${mode.icon} ${mode.label.replace(mode.icon + ' ', '')}</span>
        </label>
      </div>`;
    }

    // Copilot queue status
    html += `<div class="copilot-queue-status" id="copilotQueueStatus"></div>`;
    html += '</div></div>';

    // ── Section 5: Семантический поиск ──
    const vc = this.vectorConfig || {};
    const vcProvider = vc.embed_provider || 'ollama';
    const vcModel = vc.embed_model || 'nomic-embed-text';
    const vcBaseUrl = vc.embed_base_url || '';
    const vcKeyPlaceholder = vc.embed_api_key_set
      ? _settingsUiText('vector.api_key_saved_placeholder', 'Ключ сохранён, новый заменит его')
      : _settingsUiText('vector.api_key_placeholder', 'sk-...');
    const vcStatus = vc.status || '';
    const vcDocs = vc.indexed_docs || 0;

    html += `<div class="settings-section" data-settings-block="vector">
      <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
        <span>${_settingsUiText('sections.vector', 'Семантический поиск')}</span><span class="settings-chevron">${esc(sectionChevron)}</span>
      </div>
      <div class="settings-section-body">
        <div class="settings-hint-spaced settings-hint">
          ${_settingsUiText('sections.vector_hint', 'Поиск по смыслу работает независимо от основной языковой модели.')}
          ${vcStatus ? `<br><span class="settings-secondary">${esc(_settingsUiFmt('vector.status_line', 'Статус: {status} · {count} документов', {status: vcStatus, count: vcDocs}))}</span>` : ''}
        </div>

        <div class="mode-model-row">
          <span class="mode-label-text">${_settingsUiText('vector.provider_label', 'Провайдер')}</span>
          <select class="mode-model-select" id="vecProviderSelect"
            onchange="settingsMgr._onVecProviderChange(this.value)">
            <option value="ollama" ${vcProvider === 'ollama' ? 'selected' : ''}>${_settingsUiText('vector.option_ollama', 'Ollama (локальный)')}</option>
            <option value="openai_compat" ${vcProvider === 'openai_compat' ? 'selected' : ''}>${_settingsUiText('vector.option_openai_compat', 'Совместимый с OpenAI')}</option>
            <option value="disabled" ${vcProvider === 'disabled' ? 'selected' : ''}>${_settingsUiText('vector.option_disabled', 'Отключён')}</option>
          </select>
        </div>

        <div id="vecOllamaSettings" ${vcProvider === 'ollama' ? '' : 'hidden'}>
          <div class="mode-model-row">
            <span class="mode-label-text">${_settingsUiText('vector.model_label', 'Модель')}</span>
            <select class="mode-model-select" id="vecOllamaModel"
              onchange="settingsMgr._saveVectorConfig()">
              ${this._getOllamaEmbedModels(vcModel).map(m =>
                `<option value="${esc(m.name)}" ${m.name === vcModel ? 'selected' : ''}>${esc(m.label)}</option>`
              ).join('')}
            </select>
          </div>
          <div class="settings-hint">${_settingsUiText('sections.vector_install_hint', 'Для установки модели: <code>ollama pull nomic-embed-text</code>')}</div>
        </div>

        <div id="vecCloudSettings" ${vcProvider === 'openai_compat' ? '' : 'hidden'}>
          <div class="mode-model-row">
            <span class="mode-label-text">${_settingsUiText('vector.model_label', 'Модель')}</span>
            <input class="settings-grow mode-model-select" id="vecCloudModel" type="text"
              value="${esc(vcModel)}" placeholder="${esc(_settingsUiText('vector.model_placeholder', 'text-embedding-3-small'))}"
              onchange="settingsMgr._saveVectorConfig()">
          </div>
          <div class="mode-model-row">
            <span class="mode-label-text">${_settingsUiText('vector.base_url_label', 'Адрес сервера')}</span>
            <input class="settings-grow mode-model-select" id="vecCloudUrl" type="text"
              value="${esc(vcBaseUrl)}" placeholder="${esc(_settingsUiText('vector.base_url_placeholder', 'https://api.openai.com'))}"
              onchange="settingsMgr._saveVectorConfig()">
          </div>
          <div class="mode-model-row">
            <span class="mode-label-text">${_settingsUiText('vector.api_key_label', 'Ключ API')}</span>
            <input class="settings-grow mode-model-select" id="vecCloudKey" type="password"
              value="" placeholder="${esc(vcKeyPlaceholder)}" autocomplete="off"
              onchange="settingsMgr._saveVectorConfig()">
          </div>
        </div>

        <div id="vecDisabledHint" ${vcProvider === 'disabled' ? '' : 'hidden'}>
          <div class="settings-hint">${_settingsUiText('sections.vector_disabled_hint', 'Семантический поиск отключён. Текстовый поиск (FTS5) продолжает работать.')}</div>
        </div>

        <div class="settings-actions">
          <button class="btn settings-add-btn" onclick="settingsMgr._reindexVector()" title="${esc(_settingsUiText('vector.reindex_title', 'Переиндексировать все документы'))}">${_settingsUiText('vector.reindex_button', 'Переиндексация')}</button>
        </div>
      </div>
    </div>`;

    const worldFactMigration = this.worldFactMigration || {};
    const wfCounts = worldFactMigration.counts || {};
    const wfScanned = Number(wfCounts.world_facts_scanned || 0);
    const wfFound = Number(wfCounts.forbidden_found || 0);
    const wfConvertible = Number(wfCounts.convertible || 0);
    const wfDeletions = Number(wfCounts.deletions || 0);
    const wfItems = Array.isArray(worldFactMigration.items) ? worldFactMigration.items.slice(0, 6) : [];
    const wfSummary = (
      wfFound
        ? `Найдено устаревших сведений: ${wfFound}.`
        : `Проверено сведений: ${wfScanned}. Устаревших сведений не найдено.`
    );
    html += `<div class="settings-section${wfFound ? '' : ' collapsed'}" data-settings-block="hygiene">
      <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
        <span>${_settingsUiText('sections.world_fact_hygiene', 'Устаревшие сведения о людях')}${wfFound ? ` (${wfFound})` : ''}</span><span class="settings-chevron">${esc(sectionChevron)}</span>
      </div>
      <div class="settings-section-body">
        <div class="settings-hint-spaced settings-hint">
          ${_settingsUiText('sections.world_fact_hygiene_hint', 'Проверка устаревших сведений о людях. Изменения применяются после отдельного подтверждения.')}
        </div>
        <div class="settings-hint">${esc(wfSummary)}</div>
        <div class="settings-spaced-small settings-hint">
          ${esc(`Проверено: ${wfScanned} · перенести: ${wfConvertible} · удалить: ${wfDeletions}`)}
        </div>
        ${wfItems.length ? `<div class="settings-spaced copilot-queue-items">
          ${wfItems.map(item => `<div class="copilot-queue-item">
            <span class="mode-label-text">${esc(_settingsUiText('sections.legacy_item', 'Устаревшая запись'))}</span>
            <span class="settings-detail">${esc(item.action === 'convert' ? 'Перенести связь' : 'Удалить запись')}</span>
          </div>`).join('')}
        </div>` : ''}
        <div class="settings-actions">
          <button class="btn settings-add-btn" onclick="settingsMgr.refreshWorldFactIdentityMigration()">${_settingsUiText('common.check', 'Проверить')}</button>
          ${wfFound ? `<button class="btn settings-add-btn" onclick="settingsMgr.runWorldFactIdentityMigration()">${_settingsUiText('sections.world_fact_hygiene_apply', 'Обработать устаревшие сведения')}</button>` : ''}
        </div>
      </div>
    </div>`;

    // ── Section 6: Speech-to-Text (Whisper) ──
    const stt = this.sttConfig || {};
    const sttModel = stt.stt_model || 'small';
    const sttLang = stt.stt_language || 'ru';
    const sttModelChoices = stt.model_choices || ['tiny', 'base', 'small', 'medium', 'large-v3'];
    const sttLangChoices = stt.language_choices || ['auto', 'ru', 'en', 'uk', 'be', 'kk'];
    const sttNote = stt.note || 'Распознаёт речь локально через faster-whisper. Это не LLM — выбирается размер модели Whisper.';

    html += `<div class="settings-section" data-settings-block="speech">
      <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
        <span>Распознавание речи</span><span class="settings-chevron">${esc(sectionChevron)}</span>
      </div>
      <div class="settings-section-body">
        <div class="settings-hint-spaced settings-hint">${esc(sttNote)}</div>
        <div class="mode-model-row">
          <span class="mode-label-text">Модель Whisper</span>
          <select class="mode-model-select" id="sttModelSelect"
            onchange="settingsMgr._saveSttConfig()">
            ${sttModelChoices.map(m =>
              `<option value="${esc(m)}" ${m === sttModel ? 'selected' : ''}>${esc(m)}</option>`
            ).join('')}
          </select>
        </div>
        <div class="mode-model-row">
          <span class="mode-label-text">${_settingsUiText('sections.stt_language', 'Язык распознавания речи')}</span>
          <select class="mode-model-select" id="sttLangSelect"
            onchange="settingsMgr._saveSttConfig()">
            ${sttLangChoices.map(l =>
              `<option value="${esc(l)}" ${l === sttLang ? 'selected' : ''}>${esc(l)}</option>`
            ).join('')}
          </select>
        </div>
        <div class="settings-hint">tiny/base — быстро, но менее точно. small — баланс. medium/large-v3 — качество, но медленнее. Язык «auto» = автодетекция.</div>
      </div>
    </div>`;

    panel.innerHTML = html;

    // Satellite section: show version + Check for Updates button when running inside Android app
    if (window.AndroidShell && typeof AndroidShell.getSatelliteInfo === 'function') {
      try {
        const info = JSON.parse(AndroidShell.getSatelliteInfo());
        const satHtml = `<div class="settings-section" data-settings-block="satellite">
          <div class="settings-section-header" onclick="this.parentElement.classList.toggle('collapsed')">
            <span>Приложение спутника</span><span class="settings-chevron">${esc(sectionChevron)}</span>
          </div>
          <div class="settings-section-body">
            <div class="settings-hint">Версия приложения: <b>${esc(info.version || '?')}</b></div>
            <div class="settings-actions-update">
              <button class="btn settings-add-btn" id="satelliteUpdateBtn"
                onclick="settingsMgr._satelliteCheckUpdate()">Проверить обновление</button>
            </div>
          </div>
        </div>`;
        panel.insertAdjacentHTML('beforeend', satHtml);
      } catch(e) { /* ignore */ }
    }

    this._arrangePage(panel);

    // Load copilot queue status async
    this._loadCopilotQueueStatus();
  },

  _arrangePage(panel) {
    const blocks = new Map([...panel.querySelectorAll('[data-settings-block]')]
      .map(node => [node.dataset.settingsBlock, node]));
    const names = this._sectionNames();
    const assignments = {simple: ['basic', 'groups'], models: ['graph-model', 'providers', 'modes', 'pools', 'copilot'],
      privacy: ['vector', 'hygiene'], channels: [], devices: ['satellite'], advanced: ['developer', 'speech']};
    panel.innerHTML = `<div id="settingsKeyNotice" class="notice settings-key-notice" role="status" hidden></div>
      <nav class="settings-mobile-nav" aria-label="${esc(_settingsUiText('page.navigation', 'Разделы настроек'))}">${this._navigationHtml(names)}</nav>
      ${Object.entries(names).map(([key, title]) => `<section class="settings-page-section" data-settings-page="${key}" aria-labelledby="settingsHeading-${key}" hidden>
        <header class="settings-page-intro"><h2 id="settingsHeading-${key}" tabindex="-1">${esc(title)}</h2>
          <p>${esc(_settingsUiText('page.hints.' + key, ''))}</p></header>
        <div class="settings-page-content"></div></section>`).join('')}`;
    for (const [key, ids] of Object.entries(assignments)) {
      const content = panel.querySelector(`[data-settings-page="${key}"] .settings-page-content`);
      for (const id of ids) if (blocks.has(id)) content.append(blocks.get(id));
    }
    const basicBody = blocks.get('basic')?.querySelector('.settings-section-body');
    const activity = blocks.get('modes')?.querySelector('[data-settings-basic="activity"]');
    if (activity && basicBody) basicBody.append(activity);
    const groups = blocks.get('groups');
    if (groups) {
      groups.classList.add('settings-contours');
      groups.querySelectorAll('.mode-model-row').forEach((row, index) => {
        row.classList.add('settings-contour', index ? 'settings-contour-background' : 'settings-contour-conscious');
        row.querySelector('select')?.setAttribute('aria-label', row.querySelector('.mode-label-text').textContent);
      });
    }
    const links = {
      privacy: [['privacy', _settingsUiText('page.privacy_action', 'Что Koan знает и как удалить данные'), 'privacyMgr.openPanel()']],
      channels: [['channels', _settingsUiText('page.channels_action', 'Подключить и проверить каналы'), "channelsMgr.openAddChannelWizard()"]],
      devices: [['devices', _settingsUiText('page.devices_action', 'Управлять устройствами'), "switchTab('satellites')"]],
    };
    for (const [key, items] of Object.entries(links)) {
      const content = panel.querySelector(`[data-settings-page="${key}"] .settings-page-content`);
      for (const [id, label, action] of items) {
        const button = document.createElement('button');
        button.type = 'button'; button.className = 'btn settings-destination';
        button.dataset.settingsDestination = id; button.textContent = label;
        button.setAttribute('onclick', action);
        content.prepend(button);
      }
    }
    // Collapse headers are controls, including those retained from the original renderer.
    panel.querySelectorAll('.settings-section-header').forEach(header => {
      const button = document.createElement('button');
      button.type = 'button'; button.className = header.className;
      button.innerHTML = header.innerHTML;
      const section = header.parentElement;
      button.setAttribute('aria-expanded', String(!section.classList.contains('collapsed')));
      button.addEventListener('click', () => {
        section.classList.toggle('collapsed');
        button.setAttribute('aria-expanded', String(!section.classList.contains('collapsed')));
      });
      header.replaceWith(button);
    });
    const nav = document.getElementById('settingsSubnav');
    if (nav) nav.innerHTML = `<h2>${esc(_settingsUiText('page.title', 'Настройки'))}</h2>
      ${this._navigationHtml(names)}<p class="settings-nav-footer">${esc(_settingsUiText('page.footer', 'Изменения сохраняются соответствующим управлением.'))}</p>`;
    this.selectSection(this.activeSection, false);
    this.updateCredentialKeyState(this.credentialKeyState);
  },

  _sectionNames() {
    const defaults = {simple: 'Просто работай', models: 'Модели', privacy: 'Данные и приватность',
      channels: 'Каналы', devices: 'Устройства', advanced: 'Расширенные'};
    return Object.fromEntries(Object.entries(defaults).map(([key, label]) =>
      [key, _settingsUiText('page.sections.' + key, label)]));
  },

  _navigationHtml(names) {
    return Object.entries(names).map(([key, title]) => `<button type="button" class="settings-nav-item"
      data-settings-nav="${key}" aria-controls="settingsHeading-${key}" onclick="settingsMgr.selectSection('${key}')">${esc(title)}</button>`).join('');
  },

  selectSection(key, focus = true) {
    if (!Object.hasOwn(this._sectionNames(), key)) return;
    this.activeSection = key;
    document.querySelectorAll('[data-settings-page]').forEach(page => { page.hidden = page.dataset.settingsPage !== key; });
    document.querySelectorAll('[data-settings-nav]').forEach(button => {
      if (button.dataset.settingsNav === key) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    });
    if (focus) document.getElementById('settingsHeading-' + key)?.focus({preventScroll: false});
  },

  updateCredentialKeyState(state) {
    this.credentialKeyState = state;
    const notice = document.getElementById('settingsKeyNotice');
    if (!notice) return;
    notice.hidden = !state?.badge;
    notice.textContent = state?.badge ? [
      _settingsUiText('page.key_unavailable', 'Системное хранилище ключей недоступно.'),
      state.badge.text || state.badge.title || '',
    ].filter(Boolean).join(' ') : '';
  },

  _satelliteCheckUpdate() {
    const btn = document.getElementById('satelliteUpdateBtn');
    if (btn) btn.textContent = 'Проверяю...';
    try {
      if (window.AndroidShell && typeof AndroidShell.checkForUpdates === 'function') {
        AndroidShell.checkForUpdates();
        setTimeout(() => {
          if (btn) btn.textContent = 'Проверить обновление';
        }, 3000);
      }
    } catch(e) {
      if (btn) btn.textContent = 'Проверить обновление';
    }
  },

  async _loadCopilotQueueStatus() {
    try {
      const r = await fetch('/api/copilot_queue');
      const d = await r.json();
      const el = document.getElementById('copilotQueueStatus');
      if (!el) return;
      const items = d.items || [];
      if (items.length === 0) {
        el.innerHTML = `<div class="settings-queue-empty settings-hint">${_settingsUiText('common.empty_queue', 'Очередь пуста')}</div>`;
      } else {
        el.innerHTML = `<div class="settings-spaced copilot-queue-items">
          <div class="settings-hint"><strong>${_settingsUiFmt('copilot.queue_header', 'В очереди: {count}', {count: items.length})}</strong></div>
          ${items.map(it => `<div class="copilot-queue-item">
            <span class="mode-label-text">${it.mode}</span>
            <span class="settings-detail">${esc(it.title).substring(0,60)}</span>
          </div>`).join('')}
        </div>`;
      }
    } catch(e) { /* ignore */ }
  },

  // ── Vector Store helpers ──

  _getOllamaEmbedModels(currentModel) {
    // Known embed models + any from Ollama that contain "embed"
    const known = [
      {name: 'nomic-embed-text', label: _settingsUiText('models.embed_nomic', 'nomic-embed-text (137M, рекомендуется)')},
      {name: 'mxbai-embed-large', label: _settingsUiText('models.embed_mxbai', 'mxbai-embed-large (334M)')},
      {name: 'all-minilm', label: _settingsUiText('models.embed_minilm', 'all-minilm (23M, быстрая)')},
      {name: 'snowflake-arctic-embed', label: _settingsUiText('models.embed_snowflake', 'snowflake-arctic-embed (335M)')},
      {name: 'bge-m3', label: _settingsUiText('models.embed_bge', 'bge-m3 (567M, multilingual)')},
    ];
    const seen = new Set(known.map(m => m.name));
    // Add locally available embed models from Ollama
    for (const m of this.ollamaModels || []) {
      if (!seen.has(m.name) && (m.name.includes('embed') || m.name.includes('bge') || m.name.includes('minilm'))) {
        const sizeGB = m.size ? (m.size / 1e9).toFixed(1) + 'G' : '';
        known.push({
          name: m.name,
          label: _settingsUiFmt('models.local_embed_option', '{name} ({size}, локальная)', {name: m.name, size: sizeGB}),
        });
        seen.add(m.name);
      }
    }
    // Ensure currentModel is in the list
    if (currentModel && !seen.has(currentModel)) {
      known.push({name: currentModel, label: currentModel});
    }
    return known;
  },

  _onVecProviderChange(provider) {
    const ollama = document.getElementById('vecOllamaSettings');
    const cloud = document.getElementById('vecCloudSettings');
    const disabled = document.getElementById('vecDisabledHint');
    if (ollama) ollama.hidden = provider !== 'ollama';
    if (cloud) cloud.hidden = provider !== 'openai_compat';
    if (disabled) disabled.hidden = provider !== 'disabled';
    this._saveVectorConfig();
  },

  async _saveVectorConfig() {
    const provider = document.getElementById('vecProviderSelect')?.value || 'ollama';
    let model, baseUrl, apiKey;
    if (provider === 'ollama') {
      model = document.getElementById('vecOllamaModel')?.value || 'nomic-embed-text';
      baseUrl = '';
      apiKey = '';
    } else if (provider === 'openai_compat') {
      model = document.getElementById('vecCloudModel')?.value || '';
      baseUrl = document.getElementById('vecCloudUrl')?.value || '';
      apiKey = document.getElementById('vecCloudKey')?.value || '';
    } else {
      model = '';
      baseUrl = '';
      apiKey = '';
    }
    try {
      const r = await fetch('/api/vector_config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          embed_provider: provider,
          embed_model: model,
          embed_base_url: baseUrl,
          embed_api_key: apiKey,
        })
      });
      const d = await r.json();
      if (d.ok) {
        this.vectorConfig = d.config || {};
      }
    } catch(e) {
      console.error('saveVectorConfig', e);
    }
  },

  async _saveSttConfig() {
    const model = document.getElementById('sttModelSelect')?.value || 'small';
    const lang = document.getElementById('sttLangSelect')?.value || 'ru';
    try {
      const r = await fetch('/api/stt_config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({stt_model: model, stt_language: lang}),
      });
      const d = await r.json();
      if (d.ok) {
        this.sttConfig = {...this.sttConfig, stt_model: d.stt_model, stt_language: d.stt_language};
        if (typeof showToast === 'function') {
          showToast(`Распознавание речи: ${d.stt_model} / ${d.stt_language}`, 'success');
        }
      } else if (d.error) {
        if (typeof showToast === 'function') showToast(d.error, 'error');
      }
    } catch(e) {
      console.error('saveSttConfig', e);
    }
  },

  async _reindexVector() {
    const confirmed = await showAppConfirm(
      _settingsUiText('vector.reindex_confirm', 'Переиндексировать все документы? Это может занять некоторое время.'),
      {title: _settingsUiText('vector.reindex_title', 'Переиндексировать все документы')},
    );
    if (!confirmed) return;
    try {
      const r = await fetch('/api/vector_reindex', {method: 'POST'});
      const d = await r.json();
      showToast(_settingsUiFmt('vector.reindex_result', 'Переиндексация: {count} документов', {count: d.indexed || 0}), 'success');
    } catch(e) {
      showToast(_settingsUiFmt('errors.reindex_prefix', 'Ошибка переиндексации: {message}', {message: e.message}), 'error');
    }
  },

  async refreshWorldFactIdentityMigration(showStatus = true) {
    try {
      const response = await fetch('/api/world-facts/identity_migration_preview');
      const payload = await response.json();
      if (!response.ok || payload.success === false) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      this.worldFactMigration = payload || {};
      this.render();
      if (showStatus) {
        const found = Number(payload?.counts?.forbidden_found || 0);
        showToast(
          payload.summary || (found ? `Found ${found} forbidden world_facts` : 'World facts look clean'),
          found ? 'warning' : 'success',
        );
      }
    } catch(e) {
      showToast(_settingsUiError(e.message), 'error');
    }
  },

  async runWorldFactIdentityMigration() {
    const preview = this.worldFactMigration || {};
    const found = Number(preview?.counts?.forbidden_found || 0);
    if (!found) {
      await this.refreshWorldFactIdentityMigration();
      return;
    }
    const confirmed = await showAppConfirm(
      preview.summary || `Apply cleanup for ${found} legacy world_facts?`,
      {
        title: _settingsUiText('sections.world_fact_hygiene_title', 'Legacy World Fact Cleanup'),
        confirmLabel: _settingsUiText('sections.world_fact_hygiene_confirm', 'Apply cleanup'),
        cancelLabel: _settingsUiText('common.cancel', 'Отмена'),
      },
    );
    if (!confirmed) return;
    try {
      const response = await fetch('/api/world-facts/identity_migration_action', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({action: 'apply'}),
      });
      const payload = await response.json();
      if (!response.ok || payload.success === false) {
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      await this.refreshWorldFactIdentityMigration(false);
      showToast(payload.summary || 'Legacy world_fact cleanup applied', 'success');
    } catch(e) {
      showToast(_settingsUiError(e.message), 'error');
    }
  },

  async setGroupModel(group, profileKey) {
    // Φ6: групповая модель (consciousness/subconscious).
    // Пустое значение — удалить group default (наследовать глобальный).
    // ВАЖНО: бэкенд `set_group_models` инкрементально мержит словарь и
    // удаляет ключ только если он явно передан с пустым значением. Поэтому
    // отправляем `{[group]: ''}`, а не убираем ключ из payload.
    const payload = { [group]: profileKey || '' };
    try {
      const r = await fetch('/api/group_models', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({group_models: payload}),
      });
      const d = await r.json();
      if (d.ok) {
        this.groupModels = d.group_models || { ...(this.groupModels || {}), [group]: profileKey || '' };
        const grpLabel = _settingsGroupLabel(group);
        showToast(_settingsUiFmt('toasts.group_set', '{group} → {model}', {
          group: grpLabel,
          model: profileKey || _settingsUiText('common.default_label', 'дефолт'),
        }), 'success');
        // Перезагрузить чтобы пересчитать effective_model для всех режимов.
        this.load();
      } else {
        showToast(d.error || _settingsUiText('errors.generic', 'Ошибка'), 'error');
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
  },

  async setModeModel(mode, profileKey) {
    // Special case: Copilot routing
    if (profileKey === 'copilot') {
      await this.setCopilotMode(mode, true);
      this.render();
      return;
    }
    // If switching away from Copilot, disable routing
    if ((this.copilotModes || {})[mode]) {
      await this.setCopilotMode(mode, false);
    }
    // Pool assignment: use /api/model_pools assign endpoint
    if (profileKey.startsWith('pool:')) {
      const poolName = profileKey.slice(5);
      try {
        const r = await fetch('/api/model_pools', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({assign: {[mode]: poolName}})
        });
        const d = await r.json();
        if (d.ok) {
          this.modeModels = d.mode_models || this.modeModels;
          showToast(_settingsUiFmt('toasts.mode_set_pool', '{mode} → {pool}', {mode, pool: poolName}), 'success');
        } else {
          showToast(d.error || _settingsUiText('errors.generic', 'Ошибка'), 'error');
          this.load();
        }
      } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
      return;
    }
    // If switching away from pool, clear pool assignment first
    if ((this.modeModels[mode] || '').startsWith('pool:')) {
      try {
        await fetch('/api/model_pools', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({assign: {[mode]: ''}})
        });
      } catch(e) { /* continue */ }
    }
    const updated = {...this.modeModels, [mode]: profileKey};
    // Remove empty and pool entries (pool cleared above)
    for (const k of Object.keys(updated)) {
      if (!updated[k] || updated[k].startsWith('pool:')) delete updated[k];
    }
    try {
      const r = await fetch('/api/mode_models', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({mode_models: updated})
      });
      const d = await r.json();
      if (d.ok) {
        this.modeModels = d.mode_models || updated;
        showToast(_settingsUiFmt('toasts.mode_set', '{mode} → {model}', {
          mode,
          model: profileKey || _settingsUiText('common.default_model_label', 'default'),
        }), 'success');
      } else {
        showToast(d.error || _settingsUiText('errors.generic', 'Ошибка'), 'error');
        this.load(); // revert
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
  },

  async setCopilotMode(mode, enabled) {
    const updated = {...this.copilotModes};
    if (enabled) {
      updated[mode] = true;
    } else {
      delete updated[mode];
    }
    try {
      const r = await fetch('/api/mode_models', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({copilot_modes: updated})
      });
      const d = await r.json();
      if (d.ok) {
        this.copilotModes = d.copilot_modes || updated;
        const label = enabled
          ? _settingsUiText('copilot.mode_on', 'ON')
          : _settingsUiText('copilot.mode_off', 'OFF');
        showToast(_settingsUiFmt('toasts.copilot_mode', 'Copilot {mode} → {label}', {mode, label}), 'success');
      } else {
        showToast(d.error || _settingsUiText('errors.generic', 'Ошибка'), 'error');
        this.load();
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
  },

  // Check if all copilotable modes + chat are routed to Copilot
  _isAllCopilot() {
    const cp = this.copilotModes || {};
    const copilotable = this.ALL_MODES.filter(m => !['voice_llm','vision_llm','rebalance'].includes(m.id));
    return copilotable.length > 0 && copilotable.every(m => cp[m.id]) && cp['chat'];
  },

  async switchMainModel(profileKey) {
    // Special case: Copilot — route ALL background modes to Copilot
    if (profileKey === 'copilot') {
      const allModes = {};
      for (const m of this.ALL_MODES.filter(m => !['voice_llm','vision_llm','rebalance'].includes(m.id))) {
        allModes[m.id] = true;
      }
      allModes['chat'] = true;  // Proxy chat through Copilot too
      try {
        const r = await fetch('/api/mode_models', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({copilot_modes: allModes})
        });
        const d = await r.json();
        if (d.ok) {
          this.copilotModes = d.copilot_modes || allModes;
          showToast(_settingsUiText('copilot.all_to_copilot', 'Все режимы + чат → Copilot'), 'success');
          this.render();
        } else {
          showToast(d.error || _settingsUiText('errors.generic', 'Ошибка'), 'error');
          this.load();
        }
      } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
      return;
    }
    // If switching away from Copilot, disable all copilot routing
    if (this._isAllCopilot()) {
      try {
        await fetch('/api/mode_models', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({copilot_modes: {}})
        });
        this.copilotModes = {};
      } catch(e) { /* continue with model switch */ }
    }
    const target = profileKey || this.defaultModel;
    if (!target) return;
    const sel = document.getElementById('mainModelSelect');
    if (sel) sel.disabled = true;
    try {
      const doSwitch = async (force = false) => {
        const r = await fetch('/api/model/switch', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({target, force})
        });
        return r.json();
      };
      let d = await doSwitch(false);
      if (d.requires_confirmation) {
        const isPaid = (d.warning || '').includes('платн');
        const msg = isPaid
          ? _settingsUiFmt('confirmations.switch_paid', '{warning}\n\nТекущая: {current}\nНовая: {target}\n\nПлатная модель будет использоваться для ВСЕХ режимов.\nПродолжить?', {warning: d.warning, current: d.current_model, target: d.target_model})
          : _settingsUiFmt('confirmations.switch_generic', '{warning}\n\nТекущая: {current}\nНовая: {target}', {
            warning: d.warning || 'Переключить модель?',
            current: d.current_model,
            target: d.target_model,
          });
        const confirmed = await showAppConfirm(msg, {
          title: _settingsUiText('sections.main_model', 'Основная модель (по умолчанию)'),
        });
        if (!confirmed) {
          this.load(); // revert dropdown
          return;
        }
        d = await doSwitch(true);
      }
      if (d.success) {
        this.activeProfile = d.active_profile || profileKey;
        this.defaultModel = d.model || target;
        showToast(_settingsUiFmt('toasts.model_switched', 'Модель: {model}', {model: d.model || target}), 'success');
        this.render();
        updateStatus(); // refresh sidebar status display
      } else {
        showToast(d.error || _settingsUiText('errors.switch_model', 'Ошибка переключения'), 'error');
        this.load(); // revert
      }
    } catch(e) {
      showToast(_settingsUiError(e.message), 'error');
      this.load();
    } finally {
      if (sel) sel.disabled = false;
    }
  },

  async setUiLanguage(code) {
    try {
      const res = await fetch('/api/language', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ language: code }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || data.ok === false) {
        showToast(data.error || _settingsUiText('errors.language', 'Не удалось сменить язык'), 'error');
        this.render();
        return;
      }
      if (typeof loadUiManifest === 'function') {
        await loadUiManifest();
      }
      if (typeof channelsMgr !== 'undefined' && channelsMgr && typeof channelsMgr.load === 'function') {
        channelsMgr.load();
      }
      if (typeof inboxMgr !== 'undefined' && inboxMgr && typeof inboxMgr.load === 'function') {
        inboxMgr.load();
      }
      showToast(_settingsUiText('toasts.language_changed', 'Язык изменён'), 'success');
      this.render();
    } catch (e) {
      showToast(_settingsUiError(e.message), 'error');
      this.render();
    }
  },

  async setFlag(flag, value) {
    try {
      const body = {};
      body[flag] = value;
      const r = await fetch('/api/mode_models', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body)
      });
      const d = await r.json();
      if (d.ok) {
        this.locked = d.mode_models_locked;
        this.autoRebalance = d.auto_rebalance;
        this.showResourceLearnActivity = d.show_resource_learn_activity !== false;
        this.showDeveloperTools = d.show_developer_tools === true;
        const graphBlock = document.querySelector('[data-settings-block="graph-model"]');
        if (graphBlock) graphBlock.outerHTML = this._graphModelPolicyHtml();
        showToast(_settingsUiFmt('toasts.flag_set', '{flag} = {value}', {flag, value}), 'success');
        if (flag === 'show_developer_tools' && typeof loadUiManifest === 'function') {
          await loadUiManifest();
          if (value) {
            if (window.history && window.location.pathname !== '/debug/kernel') {
              window.history.pushState({}, '', '/debug/kernel');
            }
            if (typeof activateUiRouteFromLocation === 'function') activateUiRouteFromLocation();
          } else if (window.location.pathname.startsWith('/debug/')) {
            if (window.history) window.history.pushState({}, '', '/');
          }
        }
        if (typeof updateTasks === 'function') updateTasks();
        if (typeof feedLoad === 'function') feedLoad();
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
  },

  async refreshOllama() {
    try {
      const r = await fetch('/api/ollama/models');
      const d = await r.json();
      this.ollamaModels = d.models || [];
      this.render();
      showToast(_settingsUiFmt('toasts.ollama_refreshed', 'Ollama: {count} моделей', {count: this.ollamaModels.length}), 'success');
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
  },

  async deleteProfile(profileKey) {
    try {
      const r = await fetch('/api/settings/profile/delete', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({profile: profileKey})
      });
      const d = await r.json();
      if (d.ok) {
        delete this.profiles[profileKey];
        // Remove from mode_models if assigned
        for (const k of Object.keys(this.modeModels)) {
          if (this.modeModels[k] === profileKey) delete this.modeModels[k];
        }
        this.render();
        showToast(_settingsUiFmt('toasts.profile_deleted', 'Профиль {profile} удалён', {profile: profileKey}), 'success');
      } else {
        showToast(d.error || _settingsUiText('errors.generic', 'Ошибка'), 'error');
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
  },

  // ── Pool management ──

  showAddPool(editName = null) {
    const existing = editName ? (this.pools || {})[editName] : null;
    const existingModels = existing ? (existing.models || []) : [];
    const existingTimeout = existing ? (existing.timeout || 45) : 45;
    const existingMT = existing ? (existing.model_timeouts || {}) : {};
    const title = editName
      ? _settingsUiFmt('pools.modal.edit_title', 'Редактировать пул «{name}»', {name: editName})
      : _settingsUiText('pools.modal.create_title', 'Создать пул моделей');
    const btnText = editName
      ? _settingsUiText('common.save', 'Сохранить')
      : _settingsUiText('common.create', 'Создать');

    // Collect known cloud providers from profiles
    const clouds = new Set();
    for (const p of Object.values(this.profiles || {})) {
      if (p.cloud_name) clouds.add(p.cloud_name);
    }
    const cloudsList = [...clouds];
    if (!cloudsList.length) cloudsList.push('openrouter');

    const m = document.createElement('div');
    m.className = 'mgr-modal settings-modal';
    m.innerHTML = `<div class="settings-pool-modal modal-body">
      <h3>${esc(title)}</h3>
      <label>${_settingsUiText('pools.modal.name_label', 'Название пула')}</label>
      <input id="_poolName" type="text" placeholder="${esc(_settingsUiText('pools.modal.name_placeholder', 'fast_cloud'))}" autocomplete="off" value="${esc(editName || '')}" ${editName ? 'readonly class="settings-readonly"' : ''}>
      <label class="settings-spaced">${_settingsUiText('pools.modal.timeout_label', 'Таймаут по умолчанию (сек)')}</label>
      <div class="settings-spaced-bottom settings-hint">${_settingsUiText('pools.modal.timeout_hint', 'Общий таймаут пула. Можно задать отдельно для каждой модели ниже.')}</div>
      <input id="_poolTimeout" type="number" value="${existingTimeout}" min="10" max="300" class="settings-timeout">

      <div class="settings-model-picker">
        <label class="settings-picker-label">${_settingsUiText('pools.modal.models_label', 'Модели в пуле')}</label>
        <select id="_poolCloudPicker" class="settings-cloud-picker">
          ${cloudsList.map(c => `<option value="${c}">${c}</option>`).join('')}
        </select>
        <button class="btn btn-xs" id="_poolLoadBtn" onclick="settingsMgr._loadPoolModels()">${_settingsUiText('common.load_all', 'Загрузить все')}</button>
      </div>
      <div class="settings-spaced-bottom settings-hint">${_settingsUiText('pools.modal.load_hint', 'Нажмите «Загрузить все» чтобы показать полный список моделей провайдера. Или выберите из уже добавленных профилей.')}</div>

      <div class="settings-spaced-bottom model-search-bar">
        <input type="text" id="_poolSearch" class="model-search-input" placeholder="${esc(_settingsUiText('common.search_placeholder', 'Поиск модели...'))}" oninput="settingsMgr._filterPoolModels()" autocomplete="off">
        <span id="_poolSearchCount" class="model-search-counter"></span>
      </div>
      <div id="_poolModelsList" class="settings-model-list pool-model-checks">
      </div>

      <div id="_poolSelectedArea" class="settings-spaced">
        <label>${_settingsUiText('pools.modal.selected_label', 'Выбранные модели')} <span id="_poolSelectedCount">0</span></label>
        <div id="_poolSelectedModels" class="pool-selected-list"></div>
      </div>

      <div class="modal-actions">
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${_settingsUiText('common.cancel', 'Отмена')}</button>
        <button class="btn btn-primary" onclick="settingsMgr._savePool()">${btnText}</button>
      </div>
    </div>`;
    document.body.appendChild(m);
    m.addEventListener('click', (e) => { if (e.target === m) m.remove(); });

    // Store state on modal
    m._poolAllModels = [];
    m._poolPricing = {};
    m._poolSelected = new Map(); // profile_key → {model, timeout, cloud, isNew}
    m._existingMT = existingMT;
    m._defaultTimeout = existingTimeout;

    // Pre-populate with existing profiles (no fetch needed)
    this._populatePoolProfiles(existingModels, existingMT);
  },

  _populatePoolProfiles(selectedModels, modelTimeouts) {
    const m = document.querySelector('.mgr-modal');
    if (!m) return;
    const profileKeys = Object.keys(this.profiles || {}).filter(k => !k.startsWith('pool:'));
    const models = profileKeys.map(k => {
      const p = this.profiles[k];
      return {key: k, model: p.model || k, cloud: p.cloud_name || 'ollama', provider: p.provider || 'ollama'};
    });

    m._poolAllModels = models;

    // Pre-select existing models
    for (const key of selectedModels) {
      const info = models.find(x => x.key === key);
      m._poolSelected.set(key, {
        model: info ? info.model : key,
        timeout: modelTimeouts[key] || 0,
        cloud: info ? info.cloud : '',
        isNew: false,
      });
    }
    this._renderPoolModelsList();
    this._renderPoolSelected();
  },

  async _loadPoolModels() {
    const m = document.querySelector('.mgr-modal');
    if (!m) return;
    const cloud = document.getElementById('_poolCloudPicker').value;
    const btn = document.getElementById('_poolLoadBtn');

    btn.classList.add('btn-processing');
    btn.textContent = _settingsUiText('common.load_all_loading', '...');
    try {
      const r = await fetch('/api/cloud/check', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({cloud_name: cloud})
      });
      const d = await r.json();
      if (d.authenticated && d.models?.length) {
        // Build pricing map
        const pricing = {};
        if (d.model_details) {
          for (const md of d.model_details) {
            pricing[md.id] = {
              prompt: Math.round((md.pricing?.prompt || 0) * 1e6 * 100) / 100,
              completion: Math.round((md.pricing?.completion || 0) * 1e6 * 100) / 100,
              ctx: md.context_length || 0,
            };
          }
        }
        m._poolPricing = pricing;
        // Merge cloud models with existing profiles
        const existingKeys = new Set(Object.keys(this.profiles || {}));
        const merged = [];
        const seen = new Set();
        // Existing profiles first
        for (const pm of m._poolAllModels) {
          merged.push(pm);
          seen.add(pm.model);
        }
        // New cloud models
        for (const mid of d.models) {
          if (!seen.has(mid)) {
            merged.push({key: mid, model: mid, cloud, provider: 'openai_compat', isNew: !existingKeys.has(mid)});
            seen.add(mid);
          }
        }
        m._poolAllModels = merged;
        this._renderPoolModelsList();
        showToast(_settingsUiFmt('pools.loaded', '{cloud}: {count} моделей загружено', {cloud, count: d.models.length}), 'success');
      } else {
        showToast(d.error || _settingsUiText('errors.fetch_models', 'Не удалось получить модели'), 'error');
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
    finally {
      btn.classList.remove('btn-processing');
      btn.textContent = _settingsUiText('common.load_all', 'Загрузить все');
    }
  },

  _renderPoolModelsList() {
    const m = document.querySelector('.mgr-modal');
    if (!m) return;
    const query = (document.getElementById('_poolSearch')?.value || '').toLowerCase().trim();
    const all = m._poolAllModels || [];
    const pricing = m._poolPricing || {};
    const selected = m._poolSelected;
    const filtered = query ? all.filter(x => x.model.toLowerCase().includes(query) || x.key.toLowerCase().includes(query)) : all;

    const counter = document.getElementById('_poolSearchCount');
    if (counter) counter.textContent = query ? `${filtered.length} / ${all.length}` : `${all.length}`;

    const list = document.getElementById('_poolModelsList');
    if (!list) return;
    list.innerHTML = filtered.map(x => {
      const p = pricing[x.model];
      let badges = '';
      if (p) {
        if (p.prompt === 0 && p.completion === 0) {
          badges += `<span class="model-price-badge free">${_settingsUiText('common.free_badge', 'FREE')}</span>`;
        } else {
          badges += `<span class="model-price-badge">$${p.prompt}/$${p.completion}</span>`;
        }
        if (p.ctx) {
          badges += `<span class="model-ctx-badge">${p.ctx >= 1000000 ? (p.ctx/1000000).toFixed(0)+'M' : (p.ctx/1000).toFixed(0)+'K'}</span>`;
        }
      }
      const icon = _settingsProviderIcon(x.cloud && x.cloud !== 'ollama' ? 'cloud' : 'ollama');
      const newBadge = x.isNew ? `<span class="settings-model-new model-price-badge">${_settingsUiText('common.new_badge', 'NEW')}</span>` : '';
      const checked = selected.has(x.key) ? 'checked' : '';
      return `<label class="model-check-item"><input type="checkbox" value="${esc(x.key)}" data-model="${esc(x.model)}" data-cloud="${esc(x.cloud || '')}" data-isnew="${x.isNew || false}" ${checked} onchange="settingsMgr._onPoolModelToggle(this)"><span class="model-check-icon">${icon}</span><span class="model-check-name">${esc(x.model)}</span>${badges}${newBadge}</label>`;
    }).join('') || `<div class="mgr-empty">${_settingsUiText('common.no_results', 'Ничего не найдено')}</div>`;
  },

  _filterPoolModels() {
    this._renderPoolModelsList();
  },

  _onPoolModelToggle(cb) {
    const m = document.querySelector('.mgr-modal');
    if (!m) return;
    const key = cb.value;
    if (cb.checked) {
      m._poolSelected.set(key, {
        model: cb.dataset.model || key,
        timeout: 0,
        cloud: cb.dataset.cloud || '',
        isNew: cb.dataset.isnew === 'true',
      });
    } else {
      m._poolSelected.delete(key);
    }
    this._renderPoolSelected();
  },

  _renderPoolSelected() {
    const m = document.querySelector('.mgr-modal');
    if (!m) return;
    const selected = m._poolSelected;
    document.getElementById('_poolSelectedCount').textContent = selected.size;
    const area = document.getElementById('_poolSelectedModels');
    if (!area) return;
    if (!selected.size) {
      area.innerHTML = `<div class="mgr-empty">${_settingsUiText('common.empty_pool_selection', 'Выберите минимум 2 модели из списка')}</div>`;
      return;
    }
    const defTimeout = m._defaultTimeout || 45;
    let html = '';
    for (const [key, info] of selected) {
      const t = info.timeout || '';
      const displayName = info.model || key;
      html += `<div class="pool-selected-item">
        <span class="pool-selected-name" title="${esc(displayName)}">${esc(displayName)}</span>
        <div class="pool-selected-timeout">
          <input type="number" class="pool-model-timeout" min="10" max="300"
            placeholder="${defTimeout}" value="${t}"
            data-key="${esc(key)}"
            onchange="settingsMgr._onPoolModelTimeout(this)"
            title="${esc(_settingsUiFmt('pools.modal.timeout_title', 'Таймаут (пусто = {timeout}s)', {timeout: defTimeout}))}">
          <span class="pool-timeout-label">${_settingsUiText('common.seconds_short', 's')}</span>
          <button class="chip-del" onclick="settingsMgr._removePoolModel('${esc(key)}')" title="${esc(_settingsUiText('common.remove_title', 'Убрать'))}">${esc(deleteIcon)}</button>
        </div>
      </div>`;
    }
    area.innerHTML = html;
  },

  _onPoolModelTimeout(inp) {
    const m = document.querySelector('.mgr-modal');
    if (!m) return;
    const key = inp.dataset.key;
    const info = m._poolSelected.get(key);
    if (info) info.timeout = parseInt(inp.value) || 0;
  },

  _removePoolModel(key) {
    const m = document.querySelector('.mgr-modal');
    if (!m) return;
    m._poolSelected.delete(key);
    // Uncheck in list
    const cb = document.querySelector(`#_poolModelsList input[value="${CSS.escape(key)}"]`);
    if (cb) cb.checked = false;
    this._renderPoolSelected();
  },

  editPool(name) {
    this.showAddPool(name);
  },

  async validatePools() {
    showToast(_settingsUiText('pools.checking', 'Проверяю модели в пулах...'), 'info');
    try {
      const r = await fetch('/api/model_pools/validate', {method: 'POST'});
      const d = await r.json();
      if (d.error) {
        showToast(d.error, 'error');
        return;
      }
      const replaced = Object.keys(d.replaced || {}).length;
      if (replaced > 0) {
        showToast(_settingsUiFmt('pools.replaced', 'Заменено {count} моделей', {count: replaced}), 'warning');
        this.load();
      } else if (d.checked > 0) {
        showToast(_settingsUiFmt('pools.all_available', 'Все {count} моделей доступны ', {count: d.checked}), 'success');
      } else {
        showToast(d.errors?.[0] || _settingsUiText('pools.nothing', 'Нечего проверять'), 'info');
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
  },

  async _savePool() {
    const m = document.querySelector('.mgr-modal');
    if (!m) return;
    const name = (document.getElementById('_poolName').value || '').trim().replace(/\s+/g, '_');
    if (!name) return showToast(_settingsUiText('pools.name_required', 'Введите название пула'), 'warning');
    const selected = m._poolSelected;
    if (selected.size < 2) return showToast(_settingsUiText('pools.min_required', 'Выберите минимум 2 модели'), 'warning');
    const timeout = parseInt(document.getElementById('_poolTimeout').value) || 45;

    const models = [...selected.keys()];
    const modelTimeouts = {};
    for (const [key, info] of selected) {
      if (info.timeout > 0 && info.timeout !== timeout) {
        modelTimeouts[key] = info.timeout;
      }
    }

    // Auto-create profiles for new cloud models
    const newModels = [...selected.entries()].filter(([_, info]) => info.isNew);
    if (newModels.length) {
      for (const [key, info] of newModels) {
        try {
          await fetch('/api/cloud/add_profile', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name: key, model: info.model, cloud_name: info.cloud})
          });
        } catch(e) { /* will be caught by set_model_pools validation */ }
      }
    }

    try {
      const allPools = {...(this.pools || {})};
      const poolsPayload = {};
      for (const [k, v] of Object.entries(allPools)) {
        poolsPayload[k] = {models: v.models || [], timeout: v.timeout || 45, model_timeouts: v.model_timeouts || {}};
      }
      poolsPayload[name] = {models, timeout, model_timeouts: modelTimeouts};

      const r = await fetch('/api/model_pools', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({pools: poolsPayload})
      });
      const d = await r.json();
      if (d.ok) {
        const verb = allPools[name]
          ? _settingsUiText('pools.update_verb', 'обновлён')
          : _settingsUiText('pools.create_verb', 'создан');
        showToast(_settingsUiFmt('pools.created', 'Пул "{name}" {verb} ({count} мод.)', {
          name,
          verb,
          count: models.length,
        }), 'success');
        document.querySelector('.mgr-modal')?.remove();
        this.load();
      } else {
        showToast(d.error || _settingsUiText('errors.generic', 'Ошибка'), 'error');
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
  },

  async deletePool(name) {
    try {
      // Rebuild pools without the deleted one
      const poolsPayload = {};
      for (const [k, v] of Object.entries(this.pools || {})) {
        if (k !== name) poolsPayload[k] = {models: v.models || []};
      }
      // Also clear any mode assignments to this pool
      const assignClear = {};
      for (const [mode, pn] of Object.entries(this.poolAssignments || {})) {
        if (pn === name) assignClear[mode] = '';
      }

      const r = await fetch('/api/model_pools', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({pools: poolsPayload, assign: assignClear})
      });
      const d = await r.json();
      if (d.ok) {
        showToast(_settingsUiFmt('pools.deleted', 'Пул "{name}" удалён', {name}), 'success');
        this.load();
      } else {
        showToast(d.error || _settingsUiText('errors.generic', 'Ошибка'), 'error');
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
  },

  showAddProvider(presetCloud = null) {
    const m = document.createElement('div');
    m.className = 'mgr-modal settings-modal';
    const clouds = _ALL_CLOUD_PROVIDERS;
    const preset = String(presetCloud || '').trim();
    m.innerHTML = `<div class="modal-body">
      <h3>${_settingsUiText('providers.modal_title', 'Добавить провайдер')}</h3>
      <label>${_settingsUiText('providers.provider_label', 'Провайдер')}</label>
      <select id="_apCloud">
        ${clouds.map(c => `<option value="${c}"${c === preset ? ' selected' : ''}>${c}</option>`).join('')}
      </select>
      <label>${_settingsUiText('providers.api_key_label', 'Ключ API')}</label>
      <input id="_apKey" type="password" placeholder="${esc(_settingsUiText('providers.api_key_placeholder', 'sk-...'))}" autocomplete="off">
      <div class="modal-hint">${_settingsUiText('providers.key_hint', 'Ключ будет сохранён в зашифрованном хранилище Koan')}</div>
      <div class="model-search-area" id="_apModelsArea" hidden>
        <div class="model-search-header">
          <label>${_settingsUiText('providers.available_models_label', 'Доступные модели')}</label>
          <span class="model-search-counter"></span>
        </div>
        <div class="model-search-bar">
          <input type="text" id="_apSearch" class="model-search-input" placeholder="${esc(_settingsUiText('common.search_placeholder', 'Поиск модели...'))}" oninput="settingsMgr._filterModelList('_apModelsList', this.value)" autocomplete="off">
          <button class="btn btn-xs" onclick="settingsMgr._toggleAllFiltered('_apModelsList', true)" title="${esc(_settingsUiText('common.select_all_title', 'Выбрать все видимые'))}">${_settingsUiText('common.select_all_visible', ' Все')}</button>
          <button class="btn btn-xs" onclick="settingsMgr._toggleAllFiltered('_apModelsList', false)" title="${esc(_settingsUiText('common.clear_all_title', 'Снять все'))}">${_settingsUiText('common.clear_all_visible', '×')}</button>
        </div>
        <div id="_apModelsList" class="model-check-list"></div>
      </div>
      <div class="modal-actions">
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${_settingsUiText('common.cancel', 'Отмена')}</button>
        <button class="btn" id="_apCheckBtn" onclick="settingsMgr._checkProvider()">${_settingsUiText('common.check', 'Проверить')}</button>
        <button class="btn btn-primary" id="_apSaveBtn" onclick="settingsMgr._saveProviderModels()" hidden>${_settingsUiText('common.add_selected', 'Добавить выбранные')}</button>
      </div>
    </div>`;
    document.body.appendChild(m);
    m.addEventListener('click', (e) => { if (e.target === m) m.remove(); });
  },

  // ── Shared: render searchable model list into a container ──
  _renderSearchableList(listId, models, pricingMap) {
    const area = document.getElementById(listId).closest('.model-search-area') || document.getElementById(listId).parentElement;
    area.hidden = false;
    const list = document.getElementById(listId);

    // Store full model list for filtering
    list.dataset.allModels = JSON.stringify(models);
    if (pricingMap) list.dataset.pricing = JSON.stringify(pricingMap);

    this._filterModelList(listId, '');
  },

  _filterModelList(listId, query) {
    const list = document.getElementById(listId);
    if (!list || !list.dataset.allModels) return;
    const all = JSON.parse(list.dataset.allModels);
    const pricing = list.dataset.pricing ? JSON.parse(list.dataset.pricing) : {};
    const q = query.toLowerCase().trim();
    const filtered = q ? all.filter(mid => mid.toLowerCase().includes(q)) : all;

    // Update counter
    const counter = list.parentElement.querySelector('.model-search-counter');
    if (counter) counter.textContent = q ? `${filtered.length} / ${all.length}` : `${all.length}`;

    list.innerHTML = filtered.map(mid => {
      const p = pricing[mid];
      let badge = '';
      if (p) {
        if (p.prompt === 0 && p.completion === 0) {
          badge = `<span class="model-price-badge free">${_settingsUiText('common.free_badge', 'FREE')}</span>`;
        } else {
          badge = `<span class="model-price-badge">$${p.prompt}/$${p.completion}</span>`;
        }
      }
      const ctx = p && p.ctx ? `<span class="model-ctx-badge">${p.ctx >= 1000000 ? (p.ctx/1000000).toFixed(0)+'M' : (p.ctx/1000).toFixed(0)+'K'}</span>` : '';
      return `<label class="model-check-item"><input type="checkbox" value="${esc(mid)}"> <span class="model-check-name">${esc(mid)}</span>${ctx}${badge}</label>`;
    }).join('') || `<div class="mgr-empty">${_settingsUiText('common.no_results', 'Ничего не найдено')}</div>`;
  },

  _toggleAllFiltered(listId, checked) {
    const list = document.getElementById(listId);
    if (!list) return;
    list.querySelectorAll('input[type="checkbox"]').forEach(cb => { cb.checked = checked; });
  },

  async _checkProvider() {
    const cloud = document.getElementById('_apCloud').value;
    const key = document.getElementById('_apKey').value.trim();
    const btn = document.getElementById('_apCheckBtn');
    btn.classList.add('btn-processing');
    btn.textContent = _settingsUiText('common.check_loading', 'Проверка...');
    try {
      const r = await fetch('/api/cloud/check', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({cloud_name: cloud, api_key: key})
      });
      const d = await r.json();
      if (d.authenticated && d.models && d.models.length) {
        const pricingMap = {};
        if (d.model_details) {
          for (const md of d.model_details) {
            pricingMap[md.id] = {
              prompt: Math.round((md.pricing?.prompt || 0) * 1e6 * 100) / 100,
              completion: Math.round((md.pricing?.completion || 0) * 1e6 * 100) / 100,
              ctx: md.context_length || 0,
            };
          }
        }
        this._renderSearchableList('_apModelsList', d.models, pricingMap);
        document.getElementById('_apSaveBtn').hidden = false;
        showToast(_settingsUiFmt('toasts.provider_available', '{cloud}: {count} моделей доступно', {cloud, count: d.models.length}), 'success');
      } else {
        showToast(d.error || _settingsUiText('errors.connect_cloud', 'Не удалось подключиться'), 'error');
      }
    } catch(e) {
      showToast(_settingsUiError(e.message), 'error');
    } finally {
      btn.classList.remove('btn-processing');
      btn.textContent = _settingsUiText('common.check', 'Проверить');
    }
  },

  async _saveProviderModels() {
    const cloud = document.getElementById('_apCloud').value;
    const key = document.getElementById('_apKey').value.trim();
    const checks = document.querySelectorAll('#_apModelsList input:checked');
    if (!checks.length) return showToast(_settingsUiText('providers.select_one_warning', 'Выберите хотя бы одну модель'), 'warning');

    let added = 0;
    for (const cb of checks) {
      const model = cb.value;
      try {
        const r = await fetch('/api/cloud/add_profile', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({name: model, model, cloud_name: cloud, api_key: key})
        });
        const d = await r.json();
        if (d.success) added++;
        else if (d.error) showToast(d.error, 'error');
      } catch(e) { /* skip failed */ }
    }

    showToast(_settingsUiFmt('toasts.provider_added', 'Добавлено {count} моделей из {cloud}', {count: added, cloud}), 'success');
    document.querySelector('.mgr-modal')?.remove();
    this.load(); // Refresh
  },

  showAddCloud(cloudName) {
    // The browser sees only whether a key is stored, never its value
    const keySet = Object.values(this.profiles).some(p => p.cloud_name === cloudName && p.api_key_set);
    const keyPlaceholder = keySet
      ? _settingsUiText('providers.api_key_saved_placeholder', 'Ключ сохранён, новый заменит его')
      : _settingsUiText('providers.api_key_placeholder', 'sk-...');

    const m = document.createElement('div');
    m.className = 'mgr-modal settings-modal';
    m.innerHTML = `<div class="modal-body">
      <h3>${esc(_settingsUiFmt('providers.add_cloud_model_title', 'Добавить модель — {cloud}', {cloud: cloudName}))}</h3>
      <label>${_settingsUiText('providers.api_key_label', 'Ключ API')}</label>
      <input id="_acKey" type="password" placeholder="${esc(keyPlaceholder)}" autocomplete="off">
      <div class="model-search-area" id="_acModelsArea" hidden>
        <div class="model-search-header">
          <label>${_settingsUiText('providers.available_models_label', 'Доступные модели')}</label>
          <span class="model-search-counter"></span>
        </div>
        <div class="model-search-bar">
          <input type="text" id="_acSearch" class="model-search-input" placeholder="${esc(_settingsUiText('common.search_placeholder', 'Поиск модели...'))}" oninput="settingsMgr._filterModelList('_acModelsList', this.value)" autocomplete="off">
          <button class="btn btn-xs" onclick="settingsMgr._toggleAllFiltered('_acModelsList', true)" title="${esc(_settingsUiText('common.select_all_title', 'Выбрать все видимые'))}">${_settingsUiText('common.select_all_visible', ' Все')}</button>
          <button class="btn btn-xs" onclick="settingsMgr._toggleAllFiltered('_acModelsList', false)" title="${esc(_settingsUiText('common.clear_all_title', 'Снять все'))}">${_settingsUiText('common.clear_all_visible', '×')}</button>
        </div>
        <div id="_acModelsList" class="model-check-list"></div>
      </div>
      <div class="modal-actions">
        <button class="btn" onclick="this.closest('.mgr-modal').remove()">${_settingsUiText('common.cancel', 'Отмена')}</button>
        <button class="btn" id="_acCheckBtn" onclick="settingsMgr._checkCloudModels('${esc(cloudName)}')">${_settingsUiText('common.update_list', 'Обновить список')}</button>
        <button class="btn btn-primary" id="_acSaveBtn" onclick="settingsMgr._saveCloudModels('${esc(cloudName)}')" hidden>${_settingsUiText('common.add_selected', 'Добавить выбранные')}</button>
      </div>
    </div>`;
    document.body.appendChild(m);
    m.addEventListener('click', (e) => { if (e.target === m) m.remove(); });
    // Auto-check if a key is stored
    if (keySet) settingsMgr._checkCloudModels(cloudName);
  },

  async _checkCloudModels(cloudName) {
    const key = document.getElementById('_acKey').value.trim();
    const btn = document.getElementById('_acCheckBtn');
    btn.classList.add('btn-processing');
    btn.textContent = _settingsUiText('common.update_list_loading', 'Обновление...');
    try {
      const r = await fetch('/api/cloud/check', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({cloud_name: cloudName, api_key: key})
      });
      const d = await r.json();
      if (d.authenticated && d.models?.length) {
        // Filter out already-added models
        const existingModels = new Set(Object.keys(this.profiles));
        const newModels = d.models.filter(mid => !existingModels.has(mid));
        if (newModels.length) {
          const pricingMap = {};
          if (d.model_details) {
            for (const md of d.model_details) {
              if (!existingModels.has(md.id)) {
                pricingMap[md.id] = {
                  prompt: Math.round((md.pricing?.prompt || 0) * 1e6 * 100) / 100,
                  completion: Math.round((md.pricing?.completion || 0) * 1e6 * 100) / 100,
                  ctx: md.context_length || 0,
                };
              }
            }
          }
          this._renderSearchableList('_acModelsList', newModels, pricingMap);
          document.getElementById('_acSaveBtn').hidden = false;
        } else {
          const area = document.getElementById('_acModelsArea');
          area.hidden = false;
          document.getElementById('_acModelsList').innerHTML = `<div class="mgr-empty">${_settingsUiText('common.all_models_added', 'Все модели уже добавлены')}</div>`;
        }
      } else {
        showToast(d.error || _settingsUiText('errors.connect_cloud', 'Не удалось подключиться'), 'error');
      }
    } catch(e) { showToast(_settingsUiError(e.message), 'error'); }
    finally {
      btn.classList.remove('btn-processing');
      btn.textContent = _settingsUiText('common.update_list', 'Обновить список');
    }
  },

  async _saveCloudModels(cloudName) {
    const key = document.getElementById('_acKey').value.trim();
    const checks = document.querySelectorAll('#_acModelsList input:checked');
    if (!checks.length) return showToast(_settingsUiText('providers.select_one_warning', 'Выберите хотя бы одну модель'), 'warning');

    let added = 0;
    for (const cb of checks) {
      const model = cb.value;
      try {
        const r = await fetch('/api/cloud/add_profile', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({name: model, model, cloud_name: cloudName, api_key: key})
        });
        const d = await r.json();
        if (d.success) added++;
        else if (d.error) showToast(d.error, 'error');
      } catch(e) { /* skip */ }
    }

    showToast(_settingsUiFmt('toasts.cloud_added', 'Добавлено {count} моделей', {count: added}), 'success');
    document.querySelector('.mgr-modal')?.remove();
    this.load();
  }
};

if (typeof window !== 'undefined') {
  window.settingsMgr = settingsMgr;
}
