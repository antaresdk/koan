// ═══════════════════════════════════════════════════
//  SSE Events, Toasts, Suggestions, Scroll detection
// ═══════════════════════════════════════════════════

// Debounced feed refresh for live streaming events
let _feedRefreshTimer = null;
function debouncedFeedRefresh(delayMs) {
  if (_feedRefreshTimer) return; // already scheduled
  if (typeof streaming !== 'undefined' && streaming) return; // don't refresh during active chat
  _feedRefreshTimer = setTimeout(() => {
    _feedRefreshTimer = null;
    if (typeof streaming !== 'undefined' && streaming) return;
    refreshLatestFeed();
  }, delayMs || 2000);
}

// Streaming-safe wrapper for setTimeout(refreshLatestFeed, ...) calls
function scheduleRefreshFeed(delayMs) {
  if (typeof streaming !== 'undefined' && streaming) return; // skip during active chat
  setTimeout(() => {
    if (typeof streaming !== 'undefined' && streaming) return;
    refreshLatestFeed();
  }, delayMs || 1000);
}

function _bgEventDefaults() {
  return typeof getUiBackgroundActivityConfig === 'function'
    ? (getUiBackgroundActivityConfig()?.event_defaults || {})
    : {};
}

function _bgEventText(key, fallback) {
  return _bgEventDefaults()[key] || fallback;
}

function _bgEventIcon(key, fallback) {
  return _bgEventText(key, fallback);
}

function handleActivitySSE(data) {
  const t = data.type;
  const detail = data.detail || '';
  const extra = data.extra || {};

  // Mode changes
  if (t === 'reflection_start') {
    updateModeBar('reflect', true);
    bgStartActivity('reflect', detail || _bgEventText('reflection_start', 'Размышление...'));
    return;
  }
  if (t === 'task_start') {
    updateModeBar('task', true);
    bgStartActivity('task', detail || _bgEventText('task_start', 'Фоновая задача'));
    if (typeof stackMgr !== 'undefined') stackMgr.load();
    return;
  }
  if (t === 'task_paused') {
    updateModeBar(null, false);
    updateTasks();
    bgFinish('task', detail || _bgEventText('task_paused', 'Ожидание ответа пользователя'), false);
    if (typeof userReqMgr !== 'undefined') userReqMgr.load();
    scheduleRefreshFeed(500);
    return;
  }
  if (t === 'task_discovery') {
    bgAddStatusStep(
      _bgEventIcon('task_discovery_icon', '🔍'),
      detail || _bgEventText('task_discovery', 'Разведка')
    );
    return;
  }
  if (t === 'housekeep_start') {
    updateModeBar('housekeep', true);
    bgStartActivity('housekeep', detail || _bgEventText('housekeep_start', 'Наведение порядка'));
    return;
  }

  // Review start/done
  if (t === 'review_start') {
    updateModeBar('review', true);
    debouncedFeedRefresh(1000);
    return;
  }
  if (t === 'review_done') {
    updateModeBar(null, false);
    if (typeof reviewMgr !== 'undefined') reviewMgr.load();
    if (typeof taskMgr !== 'undefined') taskMgr.load();
    if (typeof stackMgr !== 'undefined') stackMgr.load();
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    updateTasks();
    scheduleRefreshFeed(1000);
    return;
  }
  // Audit done
  if (t === 'audit_done') {
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    scheduleRefreshFeed(1000);
    return;
  }

  // Context processing
  if (t === 'context_process_start') {
    updateModeBar('context_process', true);
    bgStartActivity('context_process', detail || _bgEventText('context_process_start', 'Обработка контекстов'));
    return;
  }
  if (t === 'context_process_done') {
    updateModeBar(null, false);
    bgFinish('context_process', detail, true);
    scheduleRefreshFeed(1000);
    return;
  }

  if (t === 'research_start') {
    updateModeBar('research', true);
    bgStartActivity('research', detail || _bgEventText('research_start', 'Исследование ресурсов'));
    if (typeof stackMgr !== 'undefined') stackMgr.load();
    return;
  }
  if (t === 'research_done') {
    updateModeBar(null, false);
    bgFinish('research', detail, true);
    if (typeof stackMgr !== 'undefined') stackMgr.load();
    scheduleRefreshFeed(1000);
    return;
  }

  if (t === 'strategy_start') {
    updateModeBar('strategy', true);
    bgStartActivity('strategy', detail || _bgEventText('strategy_start', 'Пересборка стратегии'));
    return;
  }
  if (t === 'strategy_done') {
    updateModeBar(null, false);
    bgFinish('strategy', detail, true);
    if (typeof stackMgr !== 'undefined') stackMgr.load();
    scheduleRefreshFeed(1000);
    return;
  }

  // Rebalance
  if (t === 'rebalance_start') {
    updateModeBar('rebalance', true);
    bgStartActivity('rebalance', detail || _bgEventText('rebalance_start', 'Ребаланс очередей'));
    return;
  }
  if (t === 'rebalance_done') {
    updateModeBar(null, false);
    bgFinish('rebalance', detail, true);
    if (typeof stackMgr !== 'undefined') stackMgr.load();
    scheduleRefreshFeed(1000);
    return;
  }

  // Task reviewing (sent to review after execution)
  if (t === 'task_reviewing') {
    updateTasks();
    if (typeof taskMgr !== 'undefined') taskMgr.load();
    if (typeof reviewMgr !== 'undefined') reviewMgr.load();
    scheduleRefreshFeed(500);
    return;
  }

  // Plan review result
  if (t === 'plan_review') {
    debouncedFeedRefresh(1000);
    return;
  }

  // Task created (from background — review, reflection)
  if (t === 'task_created') {
    updateTasks();
    if (typeof taskMgr !== 'undefined') taskMgr.load();
    if (typeof stackMgr !== 'undefined') stackMgr.load();
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    scheduleRefreshFeed(500);
    return;
  }

  // Insight saved
  if (t === 'insight_saved') {
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    if (typeof insightMgr !== 'undefined') insightMgr.load();
    scheduleRefreshFeed(500);
    return;
  }

  // User request created
  if (t === 'user_request_created') {
    if (typeof userReqMgr !== 'undefined') userReqMgr.load();
    if (typeof inboxMgr !== 'undefined') inboxMgr.load();
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    scheduleRefreshFeed(500);
    return;
  }

  // Entity type created or entity changed — refresh entity list
  if (t === 'entity_type_created' || t === 'entity_changed') {
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    return;
  }

  // Thinking tokens: satellite only needs a rare feed nudge, not full stream replay.
  if (t === 'reflection_progress' || t === 'reflect_thinking' ||
      t === 'task_thinking' || t === 'housekeep_thinking' ||
      t === 'housekeep_progress' || t === 'review_thinking') {
    const isSatellite = (typeof window !== 'undefined' &&
      String(window.location.search || '').includes('profile=satellite'));
    debouncedFeedRefresh(isSatellite ? 15000 : 3000);
    return;
  }

  // Task iterations
  if (t === 'task_iteration') {
    const n = extra.n || '?';
    const max = extra.max || '?';
    const desc = extra.desc || '';
    document.getElementById('modeIter').textContent = `${n}/${max}`;
    bgAddStep(n, max, desc);
    return;
  }

  // Plan ready
  if (t === 'plan_ready') {
    const plan = extra.plan || detail;
    bgAddPlan(plan);
    return;
  }

  // Task planning
  if (t === 'task_plan') {
    return;
  }

  // Agent response (full LLM text at each step)
  if (t === 'task_agent_response') {
    const text = extra.response || detail;
    if (text) bgAddAgentResponse(text);
    return;
  }

  // Tool calls
  if (t === 'task_tool_call') {
    const tool = extra.tool || '';
    const args = extra.args || '';
    bgAddToolCall(tool, args);
    return;
  }

  // Tool results
  if (t === 'task_tool_result') {
    const tool = extra.tool || '';
    const ok = extra.success;
    bgAddToolResult(tool, ok, ok ? (extra.preview || '') : (extra.error || ''));
    return;
  }

  if (t === 'task_step') {
    if (typeof setResourceTaskLiveTrace === 'function') {
      setResourceTaskLiveTrace({ detail, ...extra });
    }
    if (typeof updateTasks === 'function') updateTasks();
    return;
  }

  if (t === 'task_step_token') {
    if (typeof appendResourceTaskStepToken === 'function') {
      appendResourceTaskStepToken(extra.task_id, extra.token || '');
    }
    return;
  }

  // Task done/fail
  if (t === 'task_done') {
    document.getElementById('modeIter').textContent = '';
    updateModeBar(null, false);
    updateTasks();
    if (typeof taskMgr !== 'undefined') taskMgr.load();
    if (typeof reviewMgr !== 'undefined') reviewMgr.load();
    if (typeof stackMgr !== 'undefined') stackMgr.load();
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    bgFinish('task', detail, true);
    updateTokenStats();
    // Add to feed
    scheduleRefreshFeed(1000);
    return;
  }
  if (t === 'task_fail') {
    document.getElementById('modeIter').textContent = '';
    updateModeBar(null, false);
    updateTasks();
    if (typeof taskMgr !== 'undefined') taskMgr.load();
    if (typeof reviewMgr !== 'undefined') reviewMgr.load();
    if (typeof stackMgr !== 'undefined') stackMgr.load();
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    bgFinish('task', detail, false);
    updateTokenStats();
    scheduleRefreshFeed(1000);
    return;
  }

  // Housekeep done
  if (t === 'housekeep_done') {
    updateModeBar(null, false);
    updateTasks();
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    bgFinish('housekeep', detail, true);
    updateTokenStats();
    scheduleRefreshFeed(1000);
    return;
  }

  // Reflection done
  if (t === 'reflection_done') {
    updateModeBar(null, false);
    updateReflections();
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    if (typeof reviewMgr !== 'undefined') reviewMgr.load();
    bgFinish('reflect', detail, true);
    updateTokenStats();
    scheduleRefreshFeed(1000);
    return;
  }

  // Learn mode events
  if (t === 'learn_start') {
    updateModeBar('learn', true);
    bgStartActivity('learn', detail || _bgEventText('learn_start', '📚 Обучение...'));
    return;
  }
  if (t === 'learn_done') {
    updateModeBar(null, false);
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    bgFinish('learn', detail, true);
    updateTokenStats();
    scheduleRefreshFeed(1000);
    return;
  }
  if (t === 'learn_fail') {
    updateModeBar(null, false);
    bgFinish('learn', detail, false);
    updateTokenStats();
    scheduleRefreshFeed(1000);
    return;
  }

  // Digest mode events
  if (t === 'digest_start') {
    updateModeBar('digest', true);
    bgStartActivity('digest', detail || _bgEventText('digest_start', '📋 Дайджест...'));
    return;
  }
  if (t === 'digest_done') {
    updateModeBar(null, false);
    if (typeof entityMgr !== 'undefined') entityMgr.loadTypes();
    bgFinish('digest', detail, true);
    updateTokenStats();
    scheduleRefreshFeed(1000);
    return;
  }
  if (t === 'digest_fail') {
    updateModeBar(null, false);
    bgFinish('digest', detail, false);
    updateTokenStats();
    scheduleRefreshFeed(1000);
    return;
  }

  // Generic fallback — refresh feed for any new entries (resource_login_*, etc.)
  if (t === 'feed_new') {
    scheduleRefreshFeed(500);
    return;
  }
}

// ═══════════════════════════════════════════════════
//  GUI Events (SSE)
// ═══════════════════════════════════════════════════
function connectEvents() {
  if (eventSource) eventSource.close();
  // EventSource cannot carry Authorization; on the LAN the session token goes as ?token= (state.js).
  const _eventsUrl = typeof koanApiUrlWithToken === 'function' ? koanApiUrlWithToken('/api/events') : '/api/events';
  eventSource = new EventSource(_eventsUrl);
  eventSource.onmessage = (e) => {
    try {
      const evt = JSON.parse(e.data);
      if (evt.event === 'toast') showToast(evt.data.message, evt.data.level);
      if (evt.event === 'status') updateStatus();
      if (evt.event === 'suggest') showSuggestions(evt.data.actions);
      if (evt.event === 'ask_user') showAskUserFallback(evt.data);
      if (evt.event === 'activity') handleActivitySSE(evt.data);
    } catch(e) { console.warn('SSE message parse error', e); }
  };
  eventSource.onerror = () => { setTimeout(connectEvents, 5000); };
}

// ═══════════════════════════════════════════════════
//  Toasts
// ═══════════════════════════════════════════════════
function _toastUiConfig() {
  return typeof getUiChromeConfig === 'function'
    ? (getUiChromeConfig('toasts') || {})
    : {};
}

function showToast(message, level = 'info') {
  const toastCfg = _toastUiConfig();
  const icons = toastCfg.icons || {};
  const requestedLevel = level || toastCfg.default_level || 'info';
  const effectiveLevel = ['info', 'success', 'warning', 'error'].includes(requestedLevel) ? requestedLevel : 'info';
  const container = document.getElementById(toastCfg.target_id || 'toasts');
  if (!container) return;
  const toast = document.createElement('div');
  toast.className = `toast ${effectiveLevel}`;
  toast.setAttribute('role', 'status');
  const icon = document.createElement('span');
  icon.className = 'toast-icon';
  icon.setAttribute('aria-hidden', 'true');
  const defaultIcons = {info: 'mark-circle', success: 'mark-dot', warning: 'mark-diamond', error: 'mark-diamond'};
  const iconName = icons[effectiveLevel] || icons.info || defaultIcons[effectiveLevel];
  const knownMarks = ['mark-square', 'mark-circle', 'mark-person', 'mark-line', 'mark-device',
    'mark-settings', 'mark-dot', 'mark-diamond'];
  if (knownMarks.includes(iconName)) icon.classList.add('mark', iconName);
  else icon.textContent = String(iconName);
  const content = document.createElement('div');
  content.className = 'toast-message';
  if (effectiveLevel === 'error') {
    const title = document.createElement('div');
    title.textContent = toastCfg.error_title || 'Не удалось выполнить действие';
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = toastCfg.error_details_label || 'Подробности';
    const raw = document.createElement('div');
    raw.className = 'toast-detail';
    raw.textContent = String(message ?? '');
    details.append(summary, raw);
    content.append(title, details);
  } else {
    content.textContent = String(message ?? '');
  }
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'toast-close';
  close.setAttribute('aria-label', toastCfg.close_label || _dialogUiText('close_label', 'Закрыть'));
  close.textContent = toastCfg.close_icon || '✕';
  close.addEventListener('click', () => toast.remove());
  toast.append(icon, content, close);
  container.appendChild(toast);
  if (effectiveLevel !== 'error') setTimeout(() => toast.remove(), toastCfg.timeout_ms || 6000);
  return toast;
}

function showSuggestions(actions) {
  const messages = document.getElementById('messages');
  const bar = document.createElement('div');
  bar.className = 'suggest-bar';
  bar.innerHTML = actions.map(a =>
    `<button class="suggest-btn" onclick="this.parentElement.remove(); document.getElementById('input').value='${esc(a.command||a.label)}'; send();">${esc(a.label)}</button>`
  ).join('');
  messages.appendChild(bar);
  scrollDown();
}

function showAskUserFallback(data) {
  // Fallback: ask_user без действия. tools кладут его в gui_events, и он приходит с
  // вложенным evt.data (gui_app — legacy-очередь, gui_server — LegacyQueueBridge).
  // Вопрос действия идёт по шине плоскими полями (to_dict), evt.data не несёт и
  // пропускается намеренно: его показывает поток чата (feed_stream.js), второй показ
  // здесь был бы дублем.
  const messages = document.getElementById('messages');
  if (!data || !data.request_id) return;
  const html = renderAskUser(data.request_id, data.question, data.options, data.default);
  if (html) {
    const div = document.createElement('div');
    div.className = 'ask-user-fallback';
    div.innerHTML = html;
    messages.appendChild(div);
    scrollDown();
  }
}

function initScrollDetection() {
  const m = document.getElementById('messages');
  if (!m) return;

  // ── Scroll-to-bottom button ──
  m.addEventListener('scroll', function() {
    const isAtBottom = m.scrollHeight - m.scrollTop - m.clientHeight < 60;
    const scrollButton = document.getElementById('scrollToBottom');
    if (!isAtBottom && autoScrollEnabled) {
      autoScrollEnabled = false;
      scrollButton?.classList.add('visible');
    } else if (isAtBottom && !autoScrollEnabled) {
      autoScrollEnabled = true;
      scrollButton?.classList.remove('visible');
    }
  });

  // ── Infinite scroll up via IntersectionObserver on sentinel ──
  let _sentinelEl = null;
  let _io = null;

  function _triggerLoadMore() {
    if (!feed.hasMore || feed.loading || !feed.items.length) return;
    const firstId = feed.items[0]?.id;
    if (firstId) feedLoad(firstId);
  }

  function _bindSentinel(el) {
    if (_io) { _io.disconnect(); _io = null; }
    _sentinelEl = el;
    if (!el) return;
    _io = new IntersectionObserver(
      (entries) => { if (entries[0].isIntersecting) _triggerLoadMore(); },
      { root: m, rootMargin: '300px 0px 0px 0px', threshold: 0 }
    );
    _io.observe(el);
  }

  // Watch for sentinel being added/removed from messages container
  new MutationObserver(() => {
    const el = document.getElementById('feed-load-sentinel');
    if (el !== _sentinelEl) _bindSentinel(el || null);
  }).observe(m, { childList: true, subtree: false });
}
