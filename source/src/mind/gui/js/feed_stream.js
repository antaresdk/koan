// ═══════════════════════════════════════════════════
//  Feed composer, streaming, topic search, and pending-response polling
// ═══════════════════════════════════════════════════

let _streamingState = null;
let _pendingPoll = null;

function send(fromComposer = false) {
  const input = document.getElementById('input');
  const text = input.value.trim();
  if (typeof _activeChannelKey !== 'undefined' && _activeChannelKey) {
    if (!_activeChannelCanSend || !text) return;
    input.value = '';
    autoResize(input);
    _channelSend(_activeChannelKey, text);
    return;
  }
  if (fromComposer && streaming && text && _streamingState?.pendingAsk) {
    const pending = _streamingState.pendingAsk;
    respondAskUser(pending.requestId, text).then(ok => {
      if (ok && input.value.trim() === text) {
        input.value = '';
        autoResize(input);
      }
    });
    return;
  }
  if (streaming) {
    stopStreaming();
    return;
  }
  if (!text) return;
  const ctxItems = [..._attachedCtx];
  input.value = '';
  autoResize(input);
  _attachedCtx = [];
  updateContextArea();
  feedSend(text, ctxItems);
}

async function _channelSend(channelKey, text) {
  const messages = document.getElementById('messages');
  const tempEl = document.createElement('div');
  tempEl.className = 'message user';
  tempEl.innerHTML = `<div class="msg-role">я</div><div class="msg-body">${esc(text)}</div>`;
  if (messages) messages.appendChild(tempEl);
  try {
    const response = await fetch(`/api/channels/${encodeURIComponent(channelKey)}/send`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    const data = await response.json();
    if (!data.success) {
      tempEl.classList.add('error');
      tempEl.querySelector('.msg-role').textContent = '⚠';
      console.warn('channel send error', data);
    } else if (typeof channelsMgr !== 'undefined' && channelsMgr) {
      channelsMgr.load();
    }
  } catch (error) {
    tempEl.classList.add('error');
    console.warn('channel send failed', error);
  }
}

async function stopStreaming() {
  const controller = abortCtrl;
  const state = _streamingState;
  if (!controller || state?.stopping) return;
  if (state) {
    state.stopping = true;
    state.pendingAsk = null;
  }
  abortCtrl = null;
  controller.abort();
  try {
    const response = await fetch('/api/chat/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'interrupt' }),
    });
    const data = await response.json();
    if (!response.ok || data.ok !== true) throw new Error(data.error || 'Не удалось остановить ответ на сервере');
  } catch (error) {
    if (state?.bodyEl?.isConnected) {
      const note = document.createElement('div');
      note.setAttribute('role', 'alert');
      note.textContent = 'Ответ остановлен в интерфейсе. Остановка на сервере не подтверждена.';
      state.bodyEl.appendChild(note);
    }
  }
}

async function feedSend(text, ctxItems) {
  streaming = true;
  _cancelPendingPoll();
  document.querySelectorAll('.feed-local-error').forEach(el => el.remove());
  document.querySelectorAll('.bg-done-entry, .bg-live-entry').forEach(el => el.remove());
  const sendBtn = document.getElementById('sendBtn');
  if (typeof applyComposerSendButtonState === 'function') {
    applyComposerSendButtonState('processing');
  } else {
    const composerCfg = typeof getUiChromeConfig === 'function'
      ? (getUiChromeConfig('composer') || {})
      : {};
    sendBtn.disabled = false;
    sendBtn.classList.add('processing');
    sendBtn.textContent = composerCfg.send_button_processing_label || '⏹';
    sendBtn.title = composerCfg.send_button_processing_title || composerCfg.stop_generation_title || 'Остановить генерацию';
  }

  try {
    const contextIds = [...feed.selectedIds];
    const ctxTexts = ctxItems.filter(c => c.type === 'text').map(c => c.content);
    const ctxImages = ctxItems.filter(c => c.type === 'image').map(c => c.dataUrl);
    const empty = document.querySelector('.feed-empty');
    if (empty) empty.remove();

    const now = new Date();
    const pad = n => String(n).padStart(2, '0');
    const ts = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    const userEl = createFeedEntry({ id: 0, type: 'user_message', title: text, body: '', time: ts, source: 'user' });
    const main = userEl.querySelector('.feed-main');
    const insertBefore = main.querySelector('.feed-body-text') || main.querySelector('.feed-title') || main.firstChild;
    const contextCfg = typeof getUiComposerContextConfig === 'function'
      ? (getUiComposerContextConfig() || {})
      : {};
    const imageLabel = contextCfg.image_label || 'Изображение';
    const feedLabel = contextCfg.feed_label || 'Контекст';
    const textLabel = contextCfg.text_label || 'Текст';
    const selectedCountSuffix = contextCfg.selected_feed_count_suffix || 'объект(ов)';
    for (const ctx of ctxItems) {
      const chip = document.createElement('div');
      chip.className = 'context-chip';
      if (ctx.type === 'image') {
        const img = document.createElement('img');
        img.src = ctx.dataUrl;
        img.style.height = '24px';
        chip.appendChild(img);
        chip.appendChild(document.createTextNode(` ${imageLabel}`));
      } else {
        chip.appendChild(document.createTextNode(`${textLabel}: ${ctx.preview}`));
      }
      main.insertBefore(chip, insertBefore);
    }
    if (contextIds.length) {
      const chip = document.createElement('div');
      chip.className = 'context-chip';
      chip.appendChild(document.createTextNode(`💬 ${feedLabel}: ${contextIds.length} ${selectedCountSuffix}`));
      main.insertBefore(chip, insertBefore);
    }
    userEl.classList.add('new-entry');
    userEl.querySelector('.feed-check').disabled = true;
    document.getElementById('messages').appendChild(userEl);
    scrollDown();

    const koanEl = createFeedEntry({ id: 0, type: 'koan_response', title: '', body: '', time: ts, source: 'koan' });
    koanEl.classList.add('new-entry');
    koanEl.querySelector('.feed-check').disabled = true;
    koanEl.classList.add('streaming', 'thinking-skeleton');
    document.getElementById('messages').appendChild(koanEl);
    scrollDown();

    let bodyEl = koanEl.querySelector('.feed-body-text');
    if (!bodyEl) {
      bodyEl = document.createElement('div');
      bodyEl.className = 'feed-body-text';
      koanEl.querySelector('.feed-main').appendChild(bodyEl);
    }
    bodyEl.innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line"></div><div class="skeleton-line"></div>';
    let _firstToken = true;

    abortCtrl = new AbortController();
    let fullText = '';
    let askLog = '';
    let streamError = false;
    const toolCards = [];
    const showFailure = message => {
      userEl.classList.add('feed-local-error');
      koanEl.classList.add('feed-local-error');
      koanEl.classList.remove('thinking-skeleton');
      bodyEl.innerHTML = renderStreamBody(toolCards, askLog, fullText);
      const notice = document.createElement('div');
      notice.setAttribute('role', 'alert');
      notice.textContent = message;
      bodyEl.appendChild(notice);
      const input = document.getElementById('input');
      if (!fullText && !toolCards.length && !input.value && !_attachedCtx.length) {
        input.value = text;
        _attachedCtx = [...ctxItems];
        autoResize(input);
        updateContextArea();
      }
      scrollDown();
    };
    _streamingState = {
      get fullText() { return fullText; }, set fullText(v) { fullText = v; },
      get askLog() { return askLog; }, set askLog(v) { askLog = v; },
      toolCards,
      bodyEl,
    };

    try {
      const resp = await fetch('/api/feed/send', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text, context_ids: contextIds, context_texts: ctxTexts, context_images: ctxImages }),
        signal: abortCtrl.signal,
      });
      if (!resp.ok) {
        const error = new Error('Feed request rejected');
        error.userMessage = resp.status === 503
          ? 'Не удалось получить ответ: обработка сейчас недоступна.'
          : 'Не удалось получить ответ: сервер сообщил об ошибке.';
        throw error;
      }
      if (!resp.body || !resp.headers.get('content-type')?.includes('text/event-stream')) {
        throw new Error('Unexpected feed response');
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let _streamDone = false;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop();
        for (const line of lines) {
          if (!line.startsWith('data: ')) continue;
          try {
            const evt = JSON.parse(line.slice(6));
            if (evt.token) {
              if (_firstToken) {
                koanEl.classList.remove('thinking-skeleton');
                _firstToken = false;
              }
              fullText += evt.token;
              bodyEl.innerHTML = renderStreamBody(toolCards, askLog, fullText);
              scrollDown();
            }
            if (evt.event === 'tool_call') {
              if (_firstToken) {
                koanEl.classList.remove('thinking-skeleton');
                _firstToken = false;
              }
              const tc = evt.tool_call || {};
              toolCards.push({ tool: tc.name || evt.tool, args: tc.args || evt.args, status: 'running' });
              bodyEl.innerHTML = renderStreamBody(toolCards, askLog, fullText);
              scrollDown();
            }
            if (evt.event === 'tool_result') {
              const tr = evt.tool_result || {};
              const last = toolCards[toolCards.length - 1];
              if (last) {
                last.result = tr.result || evt.result;
                last.status = 'done';
              }
              fullText = '';
              bodyEl.innerHTML = renderStreamBody(toolCards, askLog, fullText);
              scrollDown();
            }
            if (evt.error) {
              streamError = true;
            }
            if (evt.event === 'ask_user') {
              if (_firstToken) {
                koanEl.classList.remove('thinking-skeleton');
                _firstToken = false;
              }
              const _askReqId = evt.request_id || evt.data?.request_id;
              const _askQuestion = evt.question || evt.data?.question;
              const _askOptions = evt.options || evt.data?.options;
              const _askDefault = evt.default || evt.data?.default;
              askLog += `\n\n${_askUserUiText('question_prefix', '❓')} **${_askQuestion || ''}**`;
              if (_askOptions && _askOptions.length) {
                askLog += '\n' + _askOptions.map((o, i) => `${i + 1}. ${o}`).join('\n');
              }
              _streamingState.pendingAsk = { requestId: _askReqId, question: _askQuestion, options: _askOptions, defaultVal: _askDefault };
              bodyEl.innerHTML = renderStreamBody(toolCards, askLog, fullText);
              scrollDown();
            }
            if (evt.done) {
              _streamingState.pendingAsk = null;
              bodyEl.innerHTML = renderStreamBody(toolCards, askLog, evt.full || fullText);
              _streamDone = true;
            }
          } catch (parseErr) {
            console.warn('SSE chunk parse error', parseErr);
          }
        }
        if (_streamDone) break;
      }
      if (!_streamDone) throw new Error('Incomplete feed response');
      if (streamError) showFailure('Не удалось завершить ответ из-за ошибки обработки.');
      koanEl.classList.remove('streaming', 'thinking-skeleton');
      document.querySelectorAll('.feed-entry[data-id="0"]:not(.feed-local-error) .feed-check').forEach(cb => cb.disabled = false);
      if (!streamError && contextIds.length) clearFeedSelection();
      setTimeout(refreshLatestFeed, 500);
    } catch (error) {
      if (error.name === 'AbortError') {
        const streamingCfg = _feedDisplayUiSection('streaming');
        const stoppedMarkdown = streamingCfg.stopped_markdown || '⏹ *Остановлено*';
        if (bodyEl && fullText) {
          bodyEl.innerHTML = renderStreamBody(toolCards, '', fullText + `\n\n${stoppedMarkdown}`);
        } else if (bodyEl) {
          bodyEl.innerHTML = renderMarkdown(stoppedMarkdown);
        }
      } else {
        showFailure(error.userMessage || 'Связь прервалась до завершения ответа. Проверьте состояние запроса перед повторной отправкой.');
      }
      const sEl = document.querySelector('.feed-entry.streaming');
      if (sEl) sEl.classList.remove('streaming', 'thinking-skeleton');
      document.querySelectorAll('.feed-entry[data-id="0"]:not(.feed-local-error) .feed-check').forEach(cb => cb.disabled = false);
      setTimeout(refreshLatestFeed, 500);
    }
  } catch (outerErr) {
    console.error('feedSend outer error', outerErr);
  } finally {
    streaming = false;
    abortCtrl = null;
    _streamingState = null;
    const _btn = document.getElementById('sendBtn');
    if (typeof applyComposerSendButtonState === 'function') {
      applyComposerSendButtonState('idle');
    } else {
      const composerCfg = typeof getUiChromeConfig === 'function'
        ? (getUiChromeConfig('composer') || {})
        : {};
      const sendCfg = composerCfg.send_button || {};
      _btn.disabled = false;
      _btn.classList.remove('processing');
      _btn.textContent = sendCfg.label || '➤';
      _btn.title = sendCfg.title || '';
    }
    scrollDown();
  }
}

async function refreshLatestFeed(retries = 0) {
  if (typeof _activeChannelKey !== 'undefined' && _activeChannelKey !== null) return;
  try {
    const response = await fetch('/api/feed?limit=50');
    const data = await response.json();
    const msgs = document.getElementById('messages');
    const temporary = '.feed-entry[data-id="0"]:not(.streaming):not(.pending-skeleton):not(.feed-local-error)';
    const hasTempEntries = msgs.querySelectorAll(temporary).length > 0;

    msgs.querySelectorAll(temporary).forEach(el => el.remove());
    for (const item of data.items) {
      const existing = msgs.querySelector(`.feed-entry[data-id="${item.id}"]`);
      if (existing) {
        const idx = feed.items.findIndex(fi => fi.id === item.id);
        const cached = idx >= 0 ? feed.items[idx] : null;
        if (cached && cached.type === item.type && cached.body === item.body && cached.title === item.title) continue;
        const fresh = createFeedEntry(item);
        existing.replaceWith(fresh);
        if (idx >= 0) feed.items[idx] = item;
      } else {
        feed.items.push(item);
        const entry = createFeedEntry(item);
        entry.classList.add('new-entry');
        let inserted = false;
        const allEntries = msgs.querySelectorAll('.feed-entry[data-id]');
        for (const el of allEntries) {
          const elId = +el.dataset.id;
          if (elId > 0 && elId > item.id) {
            msgs.insertBefore(entry, el);
            inserted = true;
            break;
          }
        }
        if (!inserted) {
          const liveEntry = msgs.querySelector('.bg-live-entry');
          if (liveEntry) msgs.insertBefore(entry, liveEntry);
          else msgs.appendChild(entry);
        }
      }
    }
    scrollDown();

    if (hasTempEntries && retries < 2) {
      const hasKoanResp = data.items.some(i => i.type === 'koan_response');
      if (!hasKoanResp) setTimeout(() => refreshLatestFeed(retries + 1), 1000);
    }
  } catch (error) {
    console.warn('refreshLatestFeed failed', error);
  }
}

function _checkPendingResponse() {
  if (streaming) return;
  if (!feed.items.length) return;
  const last = feed.items[feed.items.length - 1];
  if (last.type !== 'user_message') return;
  _showProcessingSkeleton();
  _startPendingPoll();
}

function _showProcessingSkeleton() {
  const msgs = document.getElementById('messages');
  if (msgs.querySelector('.pending-skeleton')) return;
  const processingCfg = _feedDisplayUiSection('streaming');
  const div = document.createElement('div');
  div.className = 'feed-entry type-koan_response pending-skeleton thinking-skeleton';
  div.dataset.id = '0';
  div.innerHTML =
    `<div class="feed-icon">🧠</div>
    <div class="feed-main">
      <div class="feed-meta">
        <span class="feed-type-badge koan_response">Koan</span>
        <span class="feed-time">${esc(processingCfg.processing_label || 'обрабатывает…')}</span>
      </div>
      <div class="feed-body-text">
        <div class="skeleton-line"></div>
        <div class="skeleton-line"></div>
        <div class="skeleton-line"></div>
      </div>
    </div>`;
  msgs.appendChild(div);
  scrollDown();
}

function _cancelPendingPoll() {
  if (_pendingPoll) {
    clearInterval(_pendingPoll);
    _pendingPoll = null;
  }
  document.querySelector('.pending-skeleton')?.remove();
}

function _startPendingPoll() {
  if (_pendingPoll) return;
  _pendingPoll = setInterval(async () => {
    if (streaming) return;
    await refreshLatestFeed();
    if (!feed.items.length) return;
    const last = feed.items[feed.items.length - 1];
    if (last.type !== 'user_message') {
      _cancelPendingPoll();
    } else {
      _showProcessingSkeleton();
    }
  }, 3000);
}
