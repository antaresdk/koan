/**
 * feed_shared.js — Single source of truth for feed widget configuration.
 *
 * This file is THE canonical source for feed icons, labels, and rendering helpers.
 * It is shared across three projects:
 *   1. Main Koan GUI   — source/src/mind/gui/feed_shared.js (canonical)
 *   2. Satellite widget — koan-satellite/app/src/main/assets/feed_shared.js (copy)
 *   3. Relay web UI     — koan-relay/src/web/feed_shared.js (copy)
 *
 * Sync:
 *   - Relay: koan-relay/scripts/sync_primary_feed_ui.ps1
 *   - Satellite: koan-satellite/scripts/sync_web_ui_from_primary.ps1
 * Run the consumer script in -Check mode before deploy/build to catch drift.
 */

/* ═══════════ HTML ESCAPE (fallback if host page doesn't provide one) ═══════════ */
if (typeof esc === 'undefined') {
    var esc = function(s) {
        if (!s) return '';
        return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
    };
}

/* ═══════════════════════════════════════════════════
 *  FEED TYPE ICONS
 * ═══════════════════════════════════════════════════ */
var _FEED_ICONS_DEFAULT = {
    default:'mark-dot',
    user_message:'mark-person', koan_response:'mark-circle',
    reflection:'mark-circle', reflection_live:'mark-circle',
    task_started:'mark-square', task_done:'mark-dot', task_failed:'mark-diamond', task_aborted:'mark-line',
    task_reviewing:'mark-circle', task_paused:'mark-line', task_created:'mark-square',
    plan_review:'mark-square', task_discovery_done:'mark-diamond', plan_generated:'mark-square',
    skill_learned:'mark-circle',
    review_created:'mark-circle', review_done:'mark-circle', review_live:'mark-circle',
    user_request:'mark-diamond', system:'mark-settings',
    housekeep:'mark-settings', housekeep_live:'mark-settings',
    audit_done:'mark-circle', audit_live:'mark-circle',
    rebalance_live:'mark-diamond', rebalance_done:'mark-diamond',
    context_process_live:'mark-square', context_process_done:'mark-square',
    insight_saved:'mark-diamond',
    user_task_created:'mark-square', user_answer:'mark-circle',
    task_deleted:'mark-line',
    reflection_approved:'mark-dot', reflection_rejected:'mark-diamond',
    learn_start:'mark-square', learn_done:'mark-square', learn_live:'mark-square', learn_fail:'mark-square',
    digest_live:'mark-square', digest_done:'mark-square',
    research_started:'mark-diamond', strategy_started:'mark-circle',
    resource_check:'mark-circle', resource_connect:'mark-device',
    resource_login_step:'mark-settings', resource_login_failed:'mark-diamond', resource_login_notify:'mark-dot',
    self_review_live:'mark-circle', self_review_done:'mark-circle',
    strategy_live:'mark-diamond', monitor_live:'mark-device',
    command_result:'mark-square', channel_message:'mark-circle', screenshot:'mark-square'
};

/* ═══════════════════════════════════════════════════
 *  FEED TYPE LABELS (Russian)
 * ═══════════════════════════════════════════════════ */
var _FEED_LABELS_DEFAULT = {
    user_message:'Вы', koan_response:'Koan',
    reflection:'Размышление', reflection_live:'Размышляет...',
    task_started:'Задача', task_done:'Выполнено', task_failed:'Ошибка', task_aborted:'Прервана',
    task_reviewing:'На ревью', task_paused:'Ожидание', task_created:'Новая задача',
    plan_review:'Ревью плана', task_discovery_done:'Разведка', plan_generated:'План',
    skill_learned:'Новый скилл',
    review_created:'Ревью', review_done:'Ревью', review_live:'Ревью...',
    user_request:'Вопрос', system:'Система',
    housekeep:'Уборка', housekeep_live:'Уборка...',
    audit_done:'Аудит', audit_live:'Аудит...',
    rebalance_live:'Ребаланс...', rebalance_done:'Ребаланс',
    context_process_live:'Контексты...', context_process_done:'Контексты',
    insight_saved:'Инсайт',
    user_task_created:'Задача (user)', user_answer:'Ответ',
    learn_start:'Обучение...', learn_done:'Обучение', learn_live:'Обучение...', learn_fail:'Ошибка обучения',
    digest_live:'Дайджест...', digest_done:'Дайджест',
    research_started:'Исследование...', strategy_started:'Стратегия...',
    task_deleted:'Удалено',
    reflection_approved:'Одобрено', reflection_rejected:'Отклонено',
    resource_check:'Проверка', resource_connect:'Подключение',
    resource_login_step:'Вход', resource_login_failed:'Ошибка входа', resource_login_notify:'Уведомление',
    self_review_live:'Самообзор...', self_review_done:'Самообзор',
    strategy_live:'Стратегия...', monitor_live:'Мониторинг...',
    command_result:'Результат', channel_message:'Сообщение', screenshot:'Скриншот'
};

/* ═══════════════════════════════════════════════════
 *  SOURCE LABELS — only for API-origin badges (mcp, api, mobile, etc.)
 *  Internal sources (background, task_engine, etc.) intentionally excluded.
 * ═══════════════════════════════════════════════════ */
var _FEED_SOURCE_LABELS_DEFAULT = {
    mcp: '🔌 MCP', api: '⚡ API', mobile: '📱 Mobile',
    telegram: '✈️ Telegram', webhook: '🔗 Webhook', minichat: '💬 Миничат'
};

/* ═══════════════════════════════════════════════════
 *  CONTEXT ICONS — for chain/context chips in meta row
 * ═══════════════════════════════════════════════════ */
var _FEED_CTX_ICONS_DEFAULT = {
    feed:'mark-line', task:'mark-square', reflection:'mark-circle', review:'mark-circle', resource:'mark-circle',
    file:'mark-square', url:'mark-line', skill:'mark-circle', text:'mark-square', image:'mark-square',
    entity:'mark-square', screenshot:'mark-square', request:'mark-diamond'
};

var FEED_ICONS = _feedCatalogMarks(_FEED_ICONS_DEFAULT);
var FEED_LABELS = Object.assign({}, _FEED_LABELS_DEFAULT);
var FEED_SOURCE_LABELS = Object.assign({}, _FEED_SOURCE_LABELS_DEFAULT);
var FEED_CTX_ICONS = _feedCatalogMarks(_FEED_CTX_ICONS_DEFAULT);

function _feedUiIsObject(value) {
    return !!value && typeof value === 'object' && !Array.isArray(value);
}

function _feedUiClone(value) {
    if (Array.isArray(value)) return value.map(_feedUiClone);
    if (_feedUiIsObject(value)) {
        var clone = {};
        for (var key in value) {
            if (value.hasOwnProperty(key)) clone[key] = _feedUiClone(value[key]);
        }
        return clone;
    }
    return value;
}

function _feedUiMerge(base, override) {
    if (override === undefined) return _feedUiClone(base);
    if (Array.isArray(override)) return override.map(_feedUiClone);
    if (!_feedUiIsObject(base) || !_feedUiIsObject(override)) return _feedUiClone(override);

    var result = _feedUiClone(base);
    for (var key in override) {
        if (!override.hasOwnProperty(key)) continue;
        var overrideValue = override[key];
        var baseValue = result[key];
        if (_feedUiIsObject(baseValue) && _feedUiIsObject(overrideValue)) {
            result[key] = _feedUiMerge(baseValue, overrideValue);
        } else {
            result[key] = _feedUiClone(overrideValue);
        }
    }
    return result;
}

var _FEED_DISPLAY_UI_DEFAULT = {
    details: {
        open_title: 'Открыть подробности',
        open_label: 'Подробнее →'
    },
    rag_badges: {
        indexed: { label: '🧠 RAG ✓', title: 'Проиндексировано в RAG' },
        skipped: { label: '🧠 —', title: 'Не индексируется' }
    },
    collapse: {
        expand_label: 'Показать полностью',
        collapse_label: 'Свернуть',
        line_count_suffix: 'строк',
        fields_label: 'Данные',
        fields_suffix: 'полей'
    },
    step_cards: {
        vision_prefix: 'Шаг',
        agent_response_label: 'ответ агента'
    },
    origin_refs: {
        default: { icon: '📎' },
        reflection: { icon: '💭', label_prefix: 'Размышление #' },
        task: { icon: '📋', label_prefix: 'Задача #' },
        review: { icon: '🔍', label_prefix: 'Ревью #' },
        request: { icon: '❓', label_prefix: 'Запрос #' },
        balancer: { icon: '⚖', label: 'Балансировщик' },
        user: { icon: '👤', label: 'Пользователь' }
    },
    llm_context: {
        length_units: { short: ' сим.', compact: 'к сим.' },
        seconds_suffix: 'с',
        tokens_suffix: ' tok',
        rag_chunks_suffix: ' фрагм.',
        labels: {
            answer: 'ответ',
            steps: 'шагов',
            model: 'модель',
            duration: 'время',
            mode: 'режим',
            system: 'system',
            tools: 'tools',
            resources: 'ресурсы',
            rag: 'RAG',
            context: 'контекст',
            examples: 'примеры',
            total: 'всего',
            ctx_window: 'ctx',
            budget: 'бюджет',
            prompt: 'промпт',
            system_chars: 'системный',
            tokens: 'токенов'
        },
        full_prompt_header: '⚙️ Полный контекст LLM',
        expand_hint: '▼ промпт'
    },
    topic_search: {
        loading_prefix: '🔍 Поиск:',
        error_prefix: 'Ошибка:',
        network_error: 'Ошибка сети',
        close_label: '✕ Закрыть',
        clear_label: '✕ Сбросить',
        result_forms: ['', 'а', 'ов'],
        sections: {
            feed: '📰 Лента',
            entities_prefix: '📦',
            plugins: '🔌 Плагины'
        },
        icons: {
            entity: '📄',
            plugin: '🔌'
        },
        empty_state: 'Ничего не найдено',
        filter_label: '🏷 Поиск:'
    },
    context_panel: {
        screenshot_load_error: 'Не удалось загрузить',
        domain_label: 'Домен:',
        type_label: 'Тип:',
        open_screenshot_title: 'Открыть скриншот'
    },
    composer: {
        stop_generation_title: 'Остановить генерацию'
    },
    streaming: {
        processing_label: 'обрабатывает…',
        stopped_markdown: '⏹ *Остановлено*',
        error_prefix: '⚠ Ошибка:'
    }
};

var FEED_DISPLAY_UI = _feedUiClone(_FEED_DISPLAY_UI_DEFAULT);

function _feedApplyDisplayConfig(component) {
    FEED_DISPLAY_UI = _feedUiMerge(_FEED_DISPLAY_UI_DEFAULT, component || {});
}

function getFeedDisplayUiConfig() {
    return FEED_DISPLAY_UI || _FEED_DISPLAY_UI_DEFAULT;
}

function _feedCollapseUiConfig() {
    return getFeedDisplayUiConfig().collapse || {};
}

function _feedStepUiConfig() {
    return getFeedDisplayUiConfig().step_cards || {};
}

function _feedLlmUiConfig() {
    return getFeedDisplayUiConfig().llm_context || {};
}

function _feedLlmLabel(key, fallback) {
    var labels = _feedLlmUiConfig().labels || {};
    return labels[key] || fallback;
}

// Catalog icons are decorative trusted markup; never interpret message/user icons here.
// Keep this adapter self-contained: feed_widget loads this file before utils.js.
function _feedCatalogMark(icon) {
    var family = typeof icon === 'string' && /^(mark-(?:square|circle|person|line|device|settings|dot|diamond))$/.test(icon)
        ? icon : 'mark-square';
    return '<span class="mark ' + family + '" aria-hidden="true"></span>';
}

function _feedCatalogMarks(catalog) {
    var result = {};
    for (var key in catalog) {
        if (Object.prototype.hasOwnProperty.call(catalog, key)) {
            result[key] = _feedCatalogMark(catalog[key]);
        }
    }
    return result;
}

function _feedApplyEnumCatalog(component) {
    FEED_ICONS = _feedCatalogMarks(_FEED_ICONS_DEFAULT);
    FEED_LABELS = Object.assign({}, _FEED_LABELS_DEFAULT);
    FEED_SOURCE_LABELS = Object.assign({}, _FEED_SOURCE_LABELS_DEFAULT);
    FEED_CTX_ICONS = _feedCatalogMarks(_FEED_CTX_ICONS_DEFAULT);
    if (!component || typeof component !== 'object') return;

    var types = component.types || {};
    for (var typeId in types) {
        if (!types.hasOwnProperty(typeId)) continue;
        var typeCfg = types[typeId] || {};
        if (typeCfg.icon) FEED_ICONS[typeId] = _feedCatalogMark(typeCfg.icon);
        if (typeCfg.label) FEED_LABELS[typeId] = typeCfg.label;
    }

    var sources = component.sources || {};
    for (var sourceId in sources) {
        if (!sources.hasOwnProperty(sourceId)) continue;
        var sourceCfg = sources[sourceId] || {};
        if (sourceCfg.label) FEED_SOURCE_LABELS[sourceId] = sourceCfg.label;
    }

    var contexts = component.contexts || {};
    for (var contextId in contexts) {
        if (!contexts.hasOwnProperty(contextId)) continue;
        var contextCfg = contexts[contextId] || {};
        if (contextCfg.icon) FEED_CTX_ICONS[contextId] = _feedCatalogMark(contextCfg.icon);
    }
}

function refreshFeedUiEnums() {
    if (typeof getUiComponentConfig !== 'function') {
        _feedApplyEnumCatalog(null);
        _feedApplyDisplayConfig(null);
        return;
    }
    _feedApplyEnumCatalog(getUiComponentConfig('feed_enums'));
    _feedApplyDisplayConfig(getUiComponentConfig('feed_display_ui'));
}

refreshFeedUiEnums();

/* ═══════════════════════════════════════════════════
 *  SKIP DATA KEYS — excluded from entity data section
 * ═══════════════════════════════════════════════════ */
var FEED_SKIP_DATA = new Set([
    'steps', 'screenshots', 'context_text', 'source_client',
    'task_id', 'review_id', 'entry_id',
    'context_chars', 'prompt_chars', 'system_chars',
    'total_tokens', 'input_tokens', 'output_tokens',
    'model', 'duration_s', 'rag_chunks',
    'entity_type', 'context_breakdown',
    'full_prompt', 'system_prompt_preview',
    'has_image', 'image_count',
    'llm_context', 'summary_short', 'summary_medium',
    'semantic_tags', 'rag_indexed', 'thumbnails'
]);

/* ═══════════════════════════════════════════════════
 *  COLLAPSE THRESHOLDS
 * ═══════════════════════════════════════════════════ */
var FEED_COLLAPSE_LINES = 10;
var FEED_COLLAPSE_CHARS = 600;

/* ═══════════════════════════════════════════════════
 *  HELPER: format character length
 * ═══════════════════════════════════════════════════ */
function feedFmtLen(n) {
    var units = _feedLlmUiConfig().length_units || {};
    if (n < 1000) return n + (units.short || ' сим.');
    return (n / 1000).toFixed(1) + (units.compact || 'к сим.');
}

/* ═══════════════════════════════════════════════════
 *  TOGGLE FUNCTIONS — canonical names for onclick handlers
 * ═══════════════════════════════════════════════════ */

/** Toggle step (action card) expand/collapse */
function feedTogStep(id) {
    var bd = document.getElementById(id + '_bd');
    var ar = document.getElementById(id + '_ar');
    if (bd) bd.classList.toggle('open');
    if (ar) ar.classList.toggle('open');
}

/** Toggle LLM prompt detail */
function feedTogLlm(id) {
    var det = document.getElementById(id + '_det');
    if (det) det.hidden = !det.hidden;
}

/** Toggle entity data section */
function feedTogEd(id) {
    var wrap = document.getElementById(id + '_ed');
    if (!wrap) return;
    var btn = wrap.previousElementSibling;
    var hidden = wrap.hidden;
    wrap.hidden = !hidden;
    if (btn) btn.classList.toggle('expanded', hidden);
}

/** Toggle long title expand/collapse */
function feedTogTitle(id) {
    var el = document.getElementById('tt_' + id);
    if (!el) return;
    var short = el.children[0];
    var full = el.querySelector('.tfl');
    var tog = el.querySelector('.fe-title-tog');
    if (!full) return;
    if (full.style.display === 'none') {
        full.style.display = '';
        if (short) short.style.display = 'none';
        if (tog) tog.textContent = '▲';
    } else {
        full.style.display = 'none';
        if (short) short.style.display = '';
        if (tog) tog.textContent = '▼';
    }
}

/** Toggle collapsible body */
function feedTogCol(id, btn) {
    var el = document.getElementById(id);
    if (!el) return;
    var c = el.classList.toggle('collapsed');
    if (btn) {
        var collapseCfg = _feedCollapseUiConfig();
        var ch = btn.querySelector('.chevron');
        if (ch) ch.style.transform = c ? '' : 'rotate(180deg)';
        var txt = btn.childNodes[1];
        if (txt) txt.textContent = c
            ? ' ' + (collapseCfg.expand_label || 'Показать полностью')
            : ' ' + (collapseCfg.collapse_label || 'Свернуть');
    }
}

/* ═══════════════════════════════════════════════════
 *  RENDER: Action step card
 *  Requires: global esc()
 * ═══════════════════════════════════════════════════ */
function feedRenderStep(s, uid) {
    var stepCfg = _feedStepUiConfig();
    var isV = !s.tool && (s.role === 'vision' || s.action || s.step !== undefined);
    var isText = (s.tool === '(текст)');
    var name = isV
        ? ((stepCfg.vision_prefix || 'Шаг') + ' ' + (s.step || '?') + ': ' + (s.action || '?'))
        : (isText ? (stepCfg.agent_response_label || 'ответ агента') : (s.tool || '?'));
    var isOk = isV ? (s.ok !== false) : !!s.success;
    var icon = isV ? (s.action === 'wait' ? '⏳' : '✅') : (isText ? '💬' : '🔧');

    var h = '<div class="act-card"><div class="act-hdr" onclick="feedTogStep(\'' + uid + '\')">';
    h += '<span>' + icon + '</span>';
    h += '<span class="act-name">' + esc(String(name)) + '</span>';
    h += '<span class="act-status ' + (isOk ? 'ok' : 'err') + '">' + (isOk ? '✓' : '✗') + '</span>';
    h += '<span class="act-arrow" id="' + uid + '_ar">▸</span>';
    h += '</div><div class="act-body" id="' + uid + '_bd">';
    if (s.args) {
        var a = typeof s.args === 'string' ? s.args : JSON.stringify(s.args, null, 2);
        if (a.length > 300) a = a.substring(0, 300) + '…';
        h += '<div class="act-args">' + esc(a) + '</div>';
    }
    if (s.result !== undefined) {
        var r = typeof s.result === 'string' ? s.result : JSON.stringify(s.result, null, 2);
        if (r.length > 500) r = r.substring(0, 500) + '…';
        h += '<div class="act-result">' + esc(r) + '</div>';
    }
    if (s.vision_response) {
        var vr = typeof s.vision_response === 'string' ? s.vision_response : JSON.stringify(s.vision_response);
        h += '<div class="act-result feed-shared-vision">' + esc(vr.substring(0, 300)) + '</div>';
    }
    h += '</div></div>';
    return h;
}

/* ═══════════════════════════════════════════════════
 *  RENDER: LLM context row (matches Main GUI _buildLlmContext)
 *  Requires: global esc(), feedFmtLen()
 * ═══════════════════════════════════════════════════ */
function feedRenderLlm(item, data, uid) {
    var llmCfg = _feedLlmUiConfig();
    var secondsSuffix = llmCfg.seconds_suffix || 'с';
    var tokensSuffix = llmCfg.tokens_suffix || ' tok';
    var ragChunksSuffix = llmCfg.rag_chunks_suffix || ' фрагм.';
    var llm = data.llm_context;
    var parts = [];
    var bodyLen = (item.body || '').length;
    if (bodyLen > 0) parts.push({ i: '📝', l: _feedLlmLabel('answer', 'ответ'), v: feedFmtLen(bodyLen) });
    if (data.steps && data.steps.length) parts.push({ i: '🔧', l: _feedLlmLabel('steps', 'шагов'), v: data.steps.length });
    if (data.model) parts.push({ i: '🤖', l: _feedLlmLabel('model', 'модель'), v: data.model });
    if (data.duration_s) parts.push({ i: '⏱', l: _feedLlmLabel('duration', 'время'), v: (typeof data.duration_s.toFixed === 'function' ? data.duration_s.toFixed(1) : data.duration_s) + secondsSuffix });

    var fullPrompt = '';
    if (llm && typeof llm === 'object') {
        if (llm.rag_mode) parts.push({ i: '🎯', l: _feedLlmLabel('mode', 'режим'), v: llm.rag_mode });
        if (llm.system_prompt) parts.push({ i: '⚙️', l: _feedLlmLabel('system', 'system'), v: feedFmtLen(llm.system_prompt) });
        if (llm.tools) parts.push({ i: '🔨', l: _feedLlmLabel('tools', 'tools'), v: feedFmtLen(llm.tools) });
        if (llm.resources) parts.push({ i: '📁', l: _feedLlmLabel('resources', 'ресурсы'), v: feedFmtLen(llm.resources) });
        if (llm.rag) parts.push({ i: '🧠', l: _feedLlmLabel('rag', 'RAG'), v: feedFmtLen(llm.rag) });
        if (llm.task_intel) parts.push({ i: '📊', l: _feedLlmLabel('context', 'контекст'), v: feedFmtLen(llm.task_intel) });
        if (llm.few_shot) parts.push({ i: '📚', l: _feedLlmLabel('examples', 'примеры'), v: feedFmtLen(llm.few_shot) });
        var total = llm.total || ((llm.system_prompt || 0) + (llm.tools || 0) + (llm.resources || 0)
            + (llm.rag || 0) + (llm.task_intel || 0) + (llm.few_shot || 0) + (llm.style || 0) + (llm.custom || 0));
        if (total > 0) parts.push({ i: '📦', l: _feedLlmLabel('total', 'всего'), v: feedFmtLen(total) });
        if (llm.num_ctx) parts.push({ i: '🪟', l: _feedLlmLabel('ctx_window', 'ctx'), v: llm.num_ctx.toLocaleString() });
        if (llm.instruction_budget) parts.push({ i: '💰', l: _feedLlmLabel('budget', 'бюджет'), v: llm.instruction_budget.toLocaleString() + tokensSuffix });
        if (llm.full_prompt) fullPrompt = llm.full_prompt;
    } else {
        if (data.context_chars) parts.push({ i: '📊', l: _feedLlmLabel('context', 'контекст'), v: feedFmtLen(data.context_chars) });
        if (data.prompt_chars) parts.push({ i: '💬', l: _feedLlmLabel('prompt', 'промпт'), v: feedFmtLen(data.prompt_chars) });
        if (data.system_chars) parts.push({ i: '⚙️', l: _feedLlmLabel('system_chars', 'системный'), v: feedFmtLen(data.system_chars) });
        if (data.total_tokens) parts.push({ i: '🔢', l: _feedLlmLabel('tokens', 'токенов'), v: data.total_tokens.toLocaleString() });
        if (data.rag_chunks) parts.push({ i: '🧠', l: _feedLlmLabel('rag', 'RAG'), v: data.rag_chunks + ragChunksSuffix });
    }

    if (!parts.length && !fullPrompt) return '';

    var h = '<div class="fe-llm" onclick="feedTogLlm(\'' + uid + '\')">';
    for (var i = 0; i < parts.length; i++) {
        if (i > 0) h += '<span class="st-sep"></span>';
        h += '<span>' + parts[i].i + '</span><span class="st-val">' + esc(String(parts[i].v)) + '</span><span class="st-lab">' + parts[i].l + '</span>';
    }
    if (fullPrompt) h += '<span class="llm-hint">' + esc(llmCfg.expand_hint || '▼ промпт') + '</span>';
    h += '</div>';
    if (fullPrompt) {
        h += '<div class="llm-detail feed-shared-prompt" id="' + uid + '_det" hidden>';
        h += '<pre class="llm-pre">' + esc(fullPrompt) + '</pre></div>';
    }
    return h;
}

/* ═══════════════════════════════════════════════════
 *  RENDER: Entity data section
 *  Requires: global esc()
 * ═══════════════════════════════════════════════════ */
function feedRenderEd(data, uid) {
    var collapseCfg = _feedCollapseUiConfig();
    var keys = [];
    for (var k in data) {
        if (data.hasOwnProperty(k) && !FEED_SKIP_DATA.has(k)) {
            var v = data[k];
            if (v !== null && v !== undefined && v !== '') keys.push(k);
        }
    }
    if (!keys.length) return '';

    var h = '<button class="fe-coltog feed-shared-data-toggle" onclick="feedTogEd(\'' + uid + '\')">';
    h += '<span>▼</span> ' + esc(collapseCfg.fields_label || 'Данные') + ' (' + keys.length + ' ' + esc(collapseCfg.fields_suffix || 'полей') + ')</button>';
    h += '<div class="fe-edata feed-shared-data" id="' + uid + '_ed" hidden>';
    for (var i = 0; i < keys.length; i++) {
        var key = keys[i], val = data[key];
        var vs = typeof val === 'string' ? val : JSON.stringify(val, null, 2);
        if (vs.length > 300) {
            h += '<div class="ed-row feed-shared-long-row">';
            h += '<span class="ed-key">' + esc(key) + '</span>';
            h += '<span class="ed-val feed-shared-long-value">' + esc(vs.substring(0, 300)) + '…</span></div>';
        } else {
            h += '<div class="ed-row"><span class="ed-key">' + esc(key) + '</span><span class="ed-val">' + esc(vs) + '</span></div>';
        }
    }
    h += '</div>';
    return h;
}
