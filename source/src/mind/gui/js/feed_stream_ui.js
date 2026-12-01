// ═══════════════════════════════════════════════════
//  Feed streaming UI helpers: ask_user, tool cards, thinking, and topic search
// ═══════════════════════════════════════════════════

function renderAskUser(requestId, question, options, defaultVal, pending = {}) {
  if (!requestId || !question) return '';
  const questionPrefix = _askUserUiText('question_prefix', '❓');
  const inputPlaceholder = _askUserUiText('input_placeholder', 'Введите ответ...');
  const submitLabel = _askUserUiText('submit_label', '➤');
  let html = `<div class="ask-user-block" id="ask-${esc(requestId)}">`;
  if (!pending.expired) html += '<span class="feed-waiting-label">Ждёт вас</span>';
  html += `<div class="ask-question">${esc(questionPrefix)} ${esc(question)}</div>`;
  if (options && options.length) {
    html += '<div class="ask-options">';
    for (const opt of options) {
      html += `<button class="ask-btn" onclick="respondAskUser('${esc(requestId)}','${esc(opt)}')">${esc(opt)}</button>`;
    }
    html += '</div>';
  }
  const defVal = defaultVal ? esc(defaultVal) : '';
  html += `<div class="ask-input-row">
    <input type="text" class="ask-input" placeholder="${esc(inputPlaceholder)}" value="${defVal}"
      onkeydown="if(event.key==='Enter')respondAskUser('${esc(requestId)}',this.value)">
    <button class="ask-submit" onclick="respondAskUser('${esc(requestId)}',this.previousElementSibling.value)">${esc(submitLabel)}</button>
  </div></div>`;
  if (pending.error) html = html.replace('</div></div>', `</div><div class="ask-error" role="alert">${esc(pending.error)}</div></div>`);
  if (pending.submitting || pending.expired) html = html.replace(/<(button|input) /g, '<$1 disabled ');
  return html;
}

async function respondAskUser(requestId, response) {
  const state = _streamingState;
  const pending = state?.pendingAsk;
  if (!pending || pending.requestId !== requestId || pending.submitting || pending.expired || state.stopping) return false;
  const repaint = () => {
    if (_streamingState === state && state.pendingAsk === pending) {
      state.bodyEl.innerHTML = renderStreamBody(state.toolCards, state.askLog, state.fullText);
    }
  };
  pending.defaultVal = response || '';
  pending.submitting = true;
  pending.error = '';
  repaint();
  try {
    const result = await fetch('/api/ask_user/respond', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ request_id: requestId, response: response || '' }),
    });
    const data = await result.json();
    if (!result.ok || data.ok !== true) {
      pending.expired = result.status === 404;
      throw new Error(data.error || 'Не удалось отправить ответ. Попробуйте ещё раз.');
    }
    // A late response must not rewrite a finished stream or a newer question.
    if (_streamingState !== state || state.pendingAsk !== pending || state.stopping) return true;
    const displayResponse = response || _askUserUiText('empty_response', '(пусто)');
    state.askLog += `\n**${_askUserUiText('answered_prefix', '✓')} ${displayResponse}**\n`;
    state.pendingAsk = null;
    state.bodyEl.innerHTML = renderStreamBody(state.toolCards, state.askLog, state.fullText);
    return true;
  } catch (error) {
    pending.error = pending.expired ? 'Вопрос уже закрыт или истёк. Дождитесь нового вопроса.' : 'Не удалось отправить ответ. Попробуйте ещё раз.';
    return false;
  } finally {
    pending.submitting = false;
    repaint();
  }
}

function _extractScreenshots(resultStr) {
  if (!resultStr) return [];
  const paths = [];
  const patterns = [
    /"screenshot_path"\s*:\s*"([^"]+)"/g,
    /"screenshot"\s*:\s*"([^"]+)"/g,
    /"path"\s*:\s*"([^"]+\.(?:png|jpg|jpeg|webp))"/gi,
    /"ref"\s*:\s*"([^"]+\.(?:png|jpg|jpeg|webp))"/gi,
  ];
  for (const rx of patterns) {
    let match;
    while ((match = rx.exec(resultStr)) !== null) paths.push(match[1]);
  }
  return [...new Set(paths)];
}

function _compactArgsPreview(args) {
  if (!args || typeof args !== 'object') return '';
  const parts = [];
  for (const [k, v] of Object.entries(args)) {
    let s;
    if (typeof v === 'string') {
      s = v.length > 60 ? v.slice(0, 57) + '…' : v;
    } else if (v === null || v === undefined) {
      s = String(v);
    } else if (typeof v === 'object') {
      s = JSON.stringify(v);
      if (s.length > 60) s = s.slice(0, 57) + '…';
    } else {
      s = String(v);
    }
    parts.push(`<span class="action-arg-k">${esc(k)}</span>=<span class="action-arg-v">${esc(s)}</span>`);
    if (parts.length >= 3) break;
  }
  const totalKeys = Object.keys(args).length;
  if (totalKeys > 3) parts.push(`<span class="action-arg-more">+${totalKeys - 3}</span>`);
  return parts.join(' ');
}

function _compactResultPreview(result) {
  if (!result) return '';
  let s = typeof result === 'string' ? result : JSON.stringify(result);
  s = s.replace(/\s+/g, ' ').trim();
  if (s.length > 120) s = s.slice(0, 117) + '…';
  return s;
}

function renderToolCards(cards) {
  if (!cards.length) return '';
  return `<div class="action-stack">` + cards.map(tc => {
    const isError = tc.result && /("error"|"success"\s*:\s*false)/.test(tc.result);
    const statusMeta = tc.status === 'done'
      ? _feedStepCardStatus(!isError)
      : _feedStepCardStatus(false, true);
    const uid = 'ac' + Math.random().toString(36).substring(2, 8);
    const argsPreview = _compactArgsPreview(tc.args);
    const resultPreview = tc.result ? _compactResultPreview(tc.result) : '';
    const argsFull = tc.args && typeof tc.args === 'object'
      ? Object.entries(tc.args).map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`).join('\n')
      : '';
    const screenshots = _extractScreenshots(tc.result);
    const imgHtml = screenshots.map(p => {
      const src = '/api/data/file?path=' + encodeURIComponent(p.replace(/\\/g, '/'));
      const panelCfg = _feedDisplayUiSection('context_panel');
      return `<div class="action-screenshot"><a href="${src}" target="_blank" title="${esc(panelCfg.open_screenshot_title || 'Открыть скриншот')}"><img src="${src}" loading="lazy"></a></div>`;
    }).join('');
    const running = tc.status !== 'done';
    return `<div class="action-card${running ? ' running' : ''}${isError ? ' err' : ''}">
      <div class="action-header" onclick="toggleAction('${uid}')">
        <span class="action-status ${statusMeta.cls}">${statusMeta.icon}</span>
        <span class="action-name">${esc(tc.tool || '?')}</span>
        ${argsPreview ? `<span class="action-args-inline">${argsPreview}</span>` : ''}
        <span class="action-arrow" id="${uid}_arrow">▸</span>
      </div>
      <div class="action-body" id="${uid}_body">
        ${argsFull ? `<div class="action-args">${esc(argsFull)}</div>` : ''}
        ${imgHtml}
        ${tc.result ? `<div class="action-result">${esc(tc.result)}</div>` : ''}
      </div>
      ${resultPreview && !running ? `<div class="action-preview">${esc(resultPreview)}</div>` : ''}
    </div>`;
  }).join('') + `</div>`;
}

function _splitThinking(text) {
  if (!text) return { thinkBlocks: [], answerText: '' };
  const blocks = [];
  const re = /<think>([\s\S]*?)(<\/think>|$)/gi;
  let answer = text;
  let match;
  while ((match = re.exec(text)) !== null) {
    const inner = match[1].trim();
    const closed = match[2].toLowerCase() === '</think>';
    if (inner) blocks.push({ text: inner, closed });
  }
  answer = answer.replace(/<think>[\s\S]*?<\/think>/gi, '');
  answer = answer.replace(/<think>[\s\S]*$/i, '');
  return { thinkBlocks: blocks, answerText: answer.trim() };
}

function renderThinkingBlocks(blocks) {
  if (!blocks || !blocks.length) return '';
  const stages = blocks.map((b, i) => {
    const label = blocks.length > 1 ? `Мысль ${i + 1}` : 'Размышление';
    const uid = 'tb' + Math.random().toString(36).substring(2, 8);
    const cls = b.closed ? 'thinking-stage' : 'thinking-stage live';
    return `<div class="${cls}">
      <div class="thinking-stage-head" onclick="toggleAction('${uid}')">
        <span class="thinking-icon">💭</span>
        <span class="thinking-label">${esc(label)}</span>
        ${!b.closed ? '<span class="thinking-dots">…</span>' : ''}
        <span class="action-arrow" id="${uid}_arrow">▸</span>
      </div>
      <div class="thinking-stage-body" id="${uid}_body">${renderMarkdown(b.text)}</div>
    </div>`;
  }).join('');
  return `<div class="thinking-wrap">${stages}</div>`;
}

function renderStreamBody(toolCards, askLog, fullText) {
  const { thinkBlocks, answerText } = _splitThinking(fullText || '');
  return renderToolCards(toolCards)
    + renderThinkingBlocks(thinkBlocks)
    + renderMarkdown(askLog + answerText)
    + (_streamingState?.pendingAsk ? renderAskUser(
      _streamingState.pendingAsk.requestId, _streamingState.pendingAsk.question,
      _streamingState.pendingAsk.options, _streamingState.pendingAsk.defaultVal,
      _streamingState.pendingAsk) : '');
}

function feedFilterByTag(tag) {
  if (_activeTagFilter === tag) {
    _activeTagFilter = null;
    _renderTagFilterBar();
    _hideTopicResults();
    feed.items = [];
    feedLoad();
  } else {
    _activeTagFilter = tag;
    _renderTagFilterBar();
    _runTopicSearch(tag);
  }
}

function feedClearTagFilter() {
  _activeTagFilter = null;
  _renderTagFilterBar();
  _hideTopicResults();
  feed.items = [];
  feedLoad();
}

async function _runTopicSearch(query) {
  const topicCfg = _feedDisplayUiSection('topic_search');
  _showTopicResults(`<div class="topic-loading">${esc(topicCfg.loading_prefix || '🔍 Поиск:')} <b>${esc(query)}</b>…</div>`);
  try {
    const response = await fetch(`/api/topic_search?query=${encodeURIComponent(query)}&limit=30`);
    const data = await response.json();
    if (!data.success) {
      _showTopicResults(`<div class="topic-error">${esc(topicCfg.error_prefix || 'Ошибка:')} ${esc(data.error || '?')}</div>`);
      return;
    }
    _renderTopicResults(data);
  } catch (error) {
    _showTopicResults(`<div class="topic-error">${esc(topicCfg.network_error || 'Ошибка сети')}</div>`);
  }
}

function _renderTopicResults(data) {
  const topicCfg = _feedDisplayUiSection('topic_search');
  const sectionCfg = topicCfg.sections || {};
  const iconCfg = topicCfg.icons || {};
  const resultForms = topicCfg.result_forms || ['', 'а', 'ов'];
  const parts = [];
  const total = data.total || 0;

  parts.push(`<div class="topic-header">
    <span>🔍 <b>${esc(data.query)}</b> — ${total} результат${_plural(total, resultForms)}</span>
    <span class="tag-filter-clear" onclick="feedClearTagFilter()">${esc(topicCfg.close_label || '✕ Закрыть')}</span>
  </div>`);

  if (data.related_tags && data.related_tags.length) {
    const tagChips = data.related_tags.slice(0, 20).map(t => {
      const active = _activeTagFilter === t ? ' active' : '';
      return `<span class="feed-tag${active}" onclick="feedFilterByTag('${esc(t)}')">${esc(t)}</span>`;
    }).join('');
    parts.push(`<div class="topic-related-tags">${tagChips}</div>`);
  }

  if (data.feed && data.feed.length) {
    parts.push(`<div class="topic-section"><div class="topic-section-title">${esc(sectionCfg.feed || '📰 Лента')} (${data.feed.length})</div>`);
    for (const item of data.feed.slice(0, 10)) {
      const icon = _feedTypeIcon(item.type);
      const tags = (item.tags || []).map(t => `<span class="feed-tag mini">${esc(t)}</span>`).join('');
      parts.push(`<div class="topic-item" onclick="_topicScrollToFeed(${item.id})">
        <span class="topic-icon">${icon}</span>
        <div class="topic-item-main">
          <div class="topic-item-title">${esc(item.title || item.body?.substring(0, 80) || '—')}</div>
          <div class="topic-item-meta">${esc(item.time || '')} ${tags}</div>
        </div>
      </div>`);
    }
    parts.push('</div>');
  }

  if (data.entities && Object.keys(data.entities).length) {
    for (const [typeId, items] of Object.entries(data.entities)) {
      parts.push(`<div class="topic-section"><div class="topic-section-title">${esc(sectionCfg.entities_prefix || '📦')} ${esc(typeId)} (${items.length})</div>`);
      for (const item of items.slice(0, 5)) {
        const tags = (item.tags || []).map(t => `<span class="feed-tag mini">${esc(t)}</span>`).join('');
        parts.push(`<div class="topic-item">
          <span class="topic-icon">${esc(iconCfg.entity || '📄')}</span>
          <div class="topic-item-main">
            <div class="topic-item-title">${esc(item.title || '—')}</div>
            <div class="topic-item-meta">${esc(item.description?.substring(0, 100) || '')} ${tags}</div>
          </div>
        </div>`);
      }
      parts.push('</div>');
    }
  }

  if (data.plugins && data.plugins.length) {
    parts.push(`<div class="topic-section"><div class="topic-section-title">${esc(sectionCfg.plugins || '🔌 Плагины')} (${data.plugins.length})</div>`);
    for (const p of data.plugins.slice(0, 5)) {
      const tags = (p.tags || []).map(t => `<span class="feed-tag mini">${esc(t)}</span>`).join('');
      parts.push(`<div class="topic-item">
        <span class="topic-icon">${esc(iconCfg.plugin || '🔌')}</span>
        <div class="topic-item-main">
          <div class="topic-item-title">${esc(p.name)}</div>
          <div class="topic-item-meta">${esc(p.description?.substring(0, 100) || '')} ${tags}</div>
        </div>
      </div>`);
    }
    parts.push('</div>');
  }

  if (total === 0) {
    parts.push(`<div class="topic-empty">${esc(topicCfg.empty_state || 'Ничего не найдено')}</div>`);
  }

  _showTopicResults(parts.join(''));
}

function _showTopicResults(html) {
  let panel = document.getElementById('topicResults');
  if (!panel) {
    panel = document.createElement('div');
    panel.id = 'topicResults';
    panel.className = 'topic-results-panel';
    const msgs = document.getElementById('messages');
    msgs.parentElement.insertBefore(panel, msgs);
  }
  panel.innerHTML = html;
  panel.style.display = 'block';
  document.getElementById('messages').style.display = 'none';
}

function _hideTopicResults() {
  const panel = document.getElementById('topicResults');
  if (panel) {
    panel.style.display = 'none';
    panel.innerHTML = '';
  }
  document.getElementById('messages').style.display = '';
}

function _topicScrollToFeed(feedId) {
  _activeTagFilter = null;
  _renderTagFilterBar();
  _hideTopicResults();
  feed.items = [];
  feedLoad().then(() => {
    const el = document.querySelector(`.feed-entry[data-id="${feedId}"]`);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      el.classList.add('highlight-flash');
      setTimeout(() => el.classList.remove('highlight-flash'), 2000);
    }
  });
}

function _feedTypeIcon(type) {
  return FEED_ICONS[type] || FEED_ICONS.default || '📌';
}

function _plural(n) {
  const forms = arguments.length > 1 && Array.isArray(arguments[1]) && arguments[1].length === 3
    ? arguments[1]
    : ['', 'а', 'ов'];
  const mod100 = n % 100;
  const mod10 = n % 10;
  if (mod100 >= 11 && mod100 <= 19) return forms[2];
  if (mod10 === 1) return forms[0];
  if (mod10 >= 2 && mod10 <= 4) return forms[1];
  return forms[2];
}

function _renderTagFilterBar() {
  const topicCfg = _feedDisplayUiSection('topic_search');
  let bar = document.getElementById('tagFilterBar');
  if (!_activeTagFilter) {
    if (bar) bar.remove();
    return;
  }
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'tagFilterBar';
    bar.className = 'tag-filter-bar';
    const msgs = document.getElementById('messages');
    msgs.parentElement.insertBefore(bar, msgs);
  }
  bar.innerHTML = `<span class="tag-filter-label">${esc(topicCfg.filter_label || '🏷 Поиск:')}</span>
    <span class="feed-tag active">${esc(_activeTagFilter)}</span>
    <span class="tag-filter-clear" onclick="feedClearTagFilter()">${esc(topicCfg.clear_label || '✕ Сбросить')}</span>`;
}
