// ═══════════════════════════════════════════════════
//  Background Activity → Main Chat integration
// ═══════════════════════════════════════════════════

let _bgCurrentMsg = null;     // Current background message element {msgEl, bubbleEl}
let _bgCurrentMode = null;    // 'reflect' | 'task' | 'housekeep'
let _bgToolCards = [];         // Tool cards for current bg message
let _bgThinkingText = '';      // Current thinking text

function _bgUiConfig() {
  return typeof getUiBackgroundActivityConfig === 'function'
    ? (getUiBackgroundActivityConfig() || {})
    : {};
}

function _bgModeConfig(mode) {
  return typeof getUiModeConfig === 'function'
    ? (getUiModeConfig(mode) || {})
    : {};
}

function _bgMessagesHost() {
  if (typeof _activeChannelKey !== 'undefined' && _activeChannelKey !== null) {
    return null;
  }
  return document.getElementById('messages');
}

function bgStartActivity(mode, title) {
  const messages = _bgMessagesHost();
  if (!messages) return;
  // Clean up any leftover live entries from previous activity
  messages.querySelectorAll('.bg-live-entry').forEach(el => el.remove());

  _bgCurrentMode = mode;
  _bgToolCards = [];
  _bgThinkingText = '';

  // Create a live feed entry in the chat area
  const bgCfg = _bgUiConfig();
  const modeCfg = _bgModeConfig(mode);
  const icon = modeCfg.activity_icon || modeCfg.icon || bgCfg.default_mode_icon || '🔧';
  const badgeLabel = bgCfg.badge_label || 'Работа';
  const now = new Date();
  const ts = now.toTimeString().substring(0, 5);

  const div = document.createElement('div');
  div.className = `feed-entry type-system bg-live-entry`;
  div.innerHTML = `<div class="feed-icon">${icon}</div>
    <div class="feed-main">
      <div class="feed-meta">
        <span class="feed-type-badge system">${esc(badgeLabel)}</span>
        <span class="feed-time">${ts}</span>
      </div>
      <div class="bg-label"><div class="bg-spinner"></div> ${esc(title)}</div>
      <div class="bg-content"></div>
    </div>`;
  messages.appendChild(div);
  scrollDown();

  _bgCurrentMsg = {
    msgEl: div,
    bubbleEl: div,
  };
}

function bgUpdateThinking(text) {
  if (!_bgCurrentMsg) return;
  const content = _bgCurrentMsg.bubbleEl.querySelector('.bg-content');
  if (!content) return;

  _bgThinkingText = text;
  let thinkEl = content.querySelector('.bg-thinking:not(.done)');
  if (!thinkEl) {
    thinkEl = document.createElement('div');
    thinkEl.className = 'bg-thinking';
    content.appendChild(thinkEl);
  }
  thinkEl.textContent = text;
  scrollDown();
}

function bgFinalizeThinking() {
  if (!_bgCurrentMsg) return;
  const thinkEl = _bgCurrentMsg.bubbleEl.querySelector('.bg-thinking:not(.done)');
  if (thinkEl) thinkEl.classList.add('done');
}

function bgAddStep(n, max, desc) {
  if (!_bgCurrentMsg) return;
  bgFinalizeThinking();
  const content = _bgCurrentMsg.bubbleEl.querySelector('.bg-content');
  if (!content) return;
  const step = document.createElement('div');
  step.className = 'bg-step-marker';
  const stepPrefix = _bgUiConfig().step_prefix || '🔄 ШАГ';
  const label = desc ? `${stepPrefix} ${n}/${max}: ${desc}` : `${stepPrefix} ${n}/${max}`;
  step.textContent = label;
  content.appendChild(step);
  scrollDown();
}

function bgAddStatusStep(icon, label) {
  if (!_bgCurrentMsg) return;
  bgFinalizeThinking();
  const content = _bgCurrentMsg.bubbleEl.querySelector('.bg-content');
  if (!content) return;
  const step = document.createElement('div');
  step.className = 'bg-step-marker';
  step.textContent = `${icon} ${label}`;
  content.appendChild(step);
  scrollDown();
}

function bgAddPlan(planText) {
  if (!_bgCurrentMsg) return;
  const content = _bgCurrentMsg.bubbleEl.querySelector('.bg-content');
  if (!content) return;
  const plan = document.createElement('div');
  plan.className = 'bg-plan-block';
  plan.textContent = planText;
  content.appendChild(plan);
  scrollDown();
}

function bgAddToolCall(toolName, argsStr) {
  if (!_bgCurrentMsg) return;
  bgFinalizeThinking();
  const content = _bgCurrentMsg.bubbleEl.querySelector('.bg-content');
  if (!content) return;
  const bgCfg = _bgUiConfig();

  const uid = 'bg_' + Math.random().toString(36).substring(2, 8);
  const card = document.createElement('div');
  card.className = 'action-card';
  card.dataset.tool = toolName;
  card.dataset.uid = uid;
  card.innerHTML = `<div class="action-header" onclick="toggleAction('${uid}')">
    <span class="action-icon">${esc(bgCfg.tool_icon || '🔧')}</span>
    <span class="action-name">${esc(toolName)}</span>
    <span class="action-status running">${esc(bgCfg.tool_running_icon || '⟳')}</span>
    <span class="action-arrow" id="${uid}_arrow">${esc(bgCfg.action_arrow_icon || '▸')}</span>
  </div>
  <div class="action-body" id="${uid}_body">
    ${argsStr ? `<div class="action-args">${esc(argsStr)}</div>` : ''}
  </div>`;
  content.appendChild(card);
  _bgToolCards.push({uid, toolName, card});
  scrollDown();
}

function bgAddToolResult(toolName, success, preview) {
  if (!_bgCurrentMsg) return;
  const bgCfg = _bgUiConfig();
  // Find the last card matching this tool
  const card = [..._bgToolCards].reverse().find(c => c.toolName === toolName);
  if (card && card.card) {
    const statusEl = card.card.querySelector('.action-status');
    if (statusEl) {
      statusEl.className = 'action-status ' + (success ? 'ok' : 'err');
      statusEl.textContent = success
        ? (bgCfg.tool_success_icon || '✓')
        : (bgCfg.tool_error_icon || '✗');
    }
    if (preview) {
      const body = document.getElementById(card.uid + '_body');
      if (body) {
        const res = document.createElement('div');
        res.className = 'action-result';
        res.textContent = preview;
        body.appendChild(res);
      }
    }
  }
  scrollDown();
}

function bgAddAgentResponse(text) {
  if (!_bgCurrentMsg) return;
  const content = _bgCurrentMsg.bubbleEl.querySelector('.bg-content');
  if (!content) return;
  // Strip <think>...</think> tags — LLM internal reasoning not useful for display
  let cleaned = text.replace(/<think>[\s\S]*?<\/think>/gi, '').trim();
  if (cleaned.length < 5) return;
  const resp = document.createElement('div');
  // Short responses — show expanded; long — collapsed with click-to-expand
  const isShort = cleaned.length < 500;
  resp.className = 'bg-agent-response' + (isShort ? '' : ' collapsed');
  resp.textContent = cleaned;
  if (!isShort) {
    resp.addEventListener('click', function(e) {
      e.stopPropagation();
      this.classList.toggle('collapsed');
    });
  }
  content.appendChild(resp);
  scrollDown();
}

function bgFinish(mode, detail, success) {
  if (!_bgCurrentMsg) return;
  bgFinalizeThinking();
  const bgCfg = _bgUiConfig();

  const label = _bgCurrentMsg.bubbleEl.querySelector('.bg-label');
  if (label) {
    label.classList.add('done');
    const icon = success
      ? (bgCfg.success_icon || '✅')
      : (bgCfg.error_icon || '❌');
    const fallback = success
      ? (bgCfg.success_fallback || 'Завершено')
      : (bgCfg.error_fallback || 'Ошибка');
    label.innerHTML = `${icon} ${esc(detail || fallback)}`;
  }

  const el = _bgCurrentMsg.msgEl;

  // Шаги остаются видимыми — НЕ сворачиваем
  // Удаляем live-entry только после прибытия персистентной фид-записи
  el.classList.remove('bg-live-entry');
  el.classList.add('bg-done-entry');
  // Даём refreshLatestFeed время (1.5с) подтянуть персистентную запись со шагами,
  // после чего live-entry удаляется чтобы не было дублей
  setTimeout(() => { if (el.parentNode) el.remove(); }, 5000);

  _bgCurrentMsg = null;
  _bgCurrentMode = null;
  _bgToolCards = [];
  _bgThinkingText = '';
}

function updateModeBar(mode, busy) {
  const bar = document.getElementById('modeBar');
  const label = document.getElementById('modeLabel');
  const pulse = document.getElementById('activityPulse');
  const bgCfg = _bgUiConfig();
  const modeCfg = _bgModeConfig(mode);
  bar.className = 'mode-bar';
  if (busy && mode) {
    bar.classList.add('active');
    if (modeCfg.bar_variant) bar.classList.add(modeCfg.bar_variant);
    label.textContent = modeCfg.busy_label || modeCfg.label || mode;
    pulse.className = 'activity-pulse';
  } else {
    label.textContent = bgCfg.idle_label || 'Ожидание';
    pulse.className = 'activity-pulse idle';
  }
}
