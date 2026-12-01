// ═══════════════════════════════════════════════════
//  Feed entry rendering, detail panels, and selection helpers
// ═══════════════════════════════════════════════════

const CHAT_TYPES = new Set(['user_message', 'koan_response', 'user_answer', 'user_request']);

function _feedDisplayUiConfig() {
  if (typeof getFeedDisplayUiConfig === 'function') {
    return getFeedDisplayUiConfig() || {};
  }
  return typeof getUiComponentConfig === 'function'
    ? (getUiComponentConfig('feed_display_ui') || {})
    : {};
}

function _feedDisplayUiSection(key) {
  const cfg = _feedDisplayUiConfig();
  return cfg && typeof cfg === 'object' ? (cfg[key] || {}) : {};
}

function _feedDisplayUiText(path, fallback) {
  const value = path.split('.').reduce((acc, key) => (
    acc && typeof acc === 'object' ? acc[key] : undefined
  ), _feedDisplayUiConfig());
  return value == null || value === '' ? fallback : value;
}

function _feedLlmLabel(key, fallback) {
  const labels = _feedDisplayUiSection('llm_context').labels || {};
  return labels[key] || fallback;
}

function _feedLlmIcon(key, fallback) {
  const icons = _feedDisplayUiSection('llm_context').icons || {};
  return icons[key] || fallback;
}

function _feedStepCardValue(key, fallback) {
  const stepCfg = _feedDisplayUiSection('step_cards');
  const bgCfg = typeof getUiBackgroundActivityConfig === 'function'
    ? (getUiBackgroundActivityConfig() || {})
    : {};
  const value = stepCfg?.[key] ?? bgCfg?.[key];
  return value == null || value === '' ? fallback : value;
}

function _feedStepCardStatus(success, isRunning = false) {
  if (isRunning) {
    return {
      cls: 'running',
      icon: _feedStepCardValue('tool_running_icon', '⟳'),
    };
  }
  return success
    ? {cls: 'ok', icon: _feedStepCardValue('tool_success_icon', '✓')}
    : {cls: 'err', icon: _feedStepCardValue('tool_error_icon', '✗')};
}

function _askUserUiConfig() {
  return typeof getUiAskUserConfig === 'function'
    ? (getUiAskUserConfig() || {})
    : {};
}

function _askUserUiText(key, fallback) {
  const value = _askUserUiConfig()?.[key];
  return value == null || value === '' ? fallback : value;
}

function _feedCollapseButtonHtml(info) {
  const collapseCfg = _feedDisplayUiSection('collapse');
  const label = collapseCfg.expand_label || 'Показать полностью';
  return `<span class="chevron">▼</span> ${esc(label)} (${esc(String(info))})`;
}

function _feedCollapseCloseHtml() {
  const collapseCfg = _feedDisplayUiSection('collapse');
  const label = collapseCfg.collapse_label || 'Свернуть';
  return `<span class="chevron">▼</span> ${esc(label)}`;
}

/**
 * Render persisted task steps as action-cards in feed entries.
 * steps: [{tool, args, success, result, step}, ...]
 */
function _renderFeedSteps(steps) {
  if (!steps || !steps.length) return '';
  const cards = steps.map(s => {
    const isVision = !s.tool && s.action;
    const isOk = isVision ? s.ok !== false : !!s.success;
    const statusMeta = _feedStepCardStatus(isOk);
    const icon = statusMeta.icon;
    const cls = statusMeta.cls;
    const uid = 'fs_' + Math.random().toString(36).substring(2, 8);

    let toolIcon;
    let toolName;
    let argsStr;
    let preview;
    if (isVision) {
      toolIcon = s.action === 'wait'
        ? _feedStepCardValue('vision_wait_icon', '⏳')
        : _feedStepCardValue('vision_success_icon', '✅');
      toolName = `${_feedDisplayUiText('step_cards.vision_prefix', 'Шаг')} ${s.step || '?'}: ${s.action || '?'}`;
      argsStr = s.reason || '';
      preview = '';
    } else {
      const isText = s.tool === '(текст)';
      toolIcon = isText
        ? _feedStepCardValue('text_icon', '💬')
        : _feedStepCardValue('tool_icon', '🔧');
      toolName = isText ? _feedStepCardValue('agent_response_label', 'ответ агента') : (s.tool || '?');
      argsStr = s.args || '';
      preview = s.result || '';
    }

    let visionExtras = '';
    if (isVision && (s.screenshot || s.vision_response)) {
      let shotHtml = '';
      if (s.screenshot) {
        const enc = encodeURIComponent(s.screenshot.replace(/\\/g, '/'));
        shotHtml = `<a href="/api/data/file?path=${enc}" target="_blank" class="vision-step-shot-link">
          <img src="/api/data/file?path=${enc}" class="vision-step-shot" alt="step screenshot"
               onerror="this.parentElement.style.display='none'" loading="lazy">
        </a>`;
      }
      let respHtml = '';
      if (s.vision_response) {
        respHtml = `<div class="vision-step-response">
          <span class="vision-resp-label">${esc(_feedStepCardValue('vision_label', '👁 Vision LLM'))}:</span>
          <pre class="vision-resp-text">${esc(s.vision_response)}</pre>
        </div>`;
      }
      visionExtras = `<div class="vision-step-context">${shotHtml}${respHtml}</div>`;
    }

    return `<div class="action-card">
      <div class="action-header" onclick="toggleAction('${uid}')">
        <span class="action-icon">${toolIcon}</span>
        <span class="action-name">${esc(toolName)}</span>
        <span class="action-status ${cls}">${icon}</span>
        <span class="action-arrow" id="${uid}_arrow">${esc(_feedStepCardValue('action_arrow_icon', '▸'))}</span>
      </div>
      <div class="action-body" id="${uid}_body">
        ${argsStr ? `<div class="action-args">${esc(argsStr)}</div>` : ''}
        ${preview ? `<div class="action-result">${esc(preview)}</div>` : ''}
        ${visionExtras}
      </div>
    </div>`;
  }).join('');
  return `<div class="feed-steps bg-content">${cards}</div>`;
}

function _sourceChip(item) {
  const src = (item.data && item.data.source_client) || item.source || '';
  const lbl = FEED_SOURCE_LABELS[src];
  if (!lbl) return '';
  return `<span class="feed-source-badge src-${esc(src)}">${lbl}</span>`;
}

const _feedEntryJsIdArg = value => {
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return JSON.stringify(String(value ?? '')).replace(/"/g, '&quot;');
};

function _feedTitleRepeatsBody(item, bodyHtml) {
  if (item.type !== 'koan_response' || !item.title || !bodyHtml) return false;
  const normalize = value => String(value).replace(/\s+/g, ' ').trim();
  const original = normalize(item.title);
  const shortened = /(?:…|\.{3})$/.test(original);
  const title = shortened ? original.replace(/(?:…|\.{3})$/, '').trim() : original;
  if (!title) return false;
  // A template keeps rendered Markdown inert while comparing its visible text.
  const fragment = document.createElement('template');
  fragment.innerHTML = bodyHtml;
  // textContent alone joins adjacent paragraphs and headings without a separator.
  fragment.content.querySelectorAll('br, p, h1, h2, h3, h4, h5, h6, li, pre, blockquote').forEach(node => {
    node.before(' ');
    node.after(' ');
  });
  return [normalize(item.body), normalize(fragment.content.textContent)].some(body => {
    if (body === title) return true;
    if (!body.startsWith(title)) return false;
    // Only an explicit ellipsis may cut a word (the executor truncates long replies).
    return shortened || !/[\p{L}\p{N}_]/u.test(body.charAt(title.length));
  });
}

function createFeedEntry(item) {
  const icon = FEED_ICONS[item.type] || FEED_ICONS.default || '📌';
  const label = FEED_LABELS[item.type] || item.type;
  const itemIdArg = _feedEntryJsIdArg(item.id);
  const sel = feed.selectedIds.has(item.id) ? ' selected' : '';
  const isBg = !CHAT_TYPES.has(item.type);
  // Human authorship is independent of transport and attached processing metadata.
  // Vision: запись является результатом vision-LLM вызова (распознаёт
  // изображение). Сигналы: llm_context.kind=='vision' ИЛИ имя модели
  // совпадает с известным vision-паттерном.
  // LLM: текстовый LLM-вызов (есть llm_context/llm_model или это chat).
  // System: системное действие без LLM (resource check, scheduler и т.д.).
  const _d = item.data || {};
  const _llmCtx = _d.llm_context || null;
  const _kind = _llmCtx && _llmCtx.kind ? String(_llmCtx.kind) : '';
  const _model = String(_d.llm_model || '').toLowerCase();
  const _VISION_PATTERNS = ['llava','bakllava','vision','-vl','qwen2-vl','qwen2.5-vl','qwen3-vl','qwen3.5','gpt-4o','claude-3','claude-4','gemini','pixtral','molmo','moondream','minicpm-v','internvl','mllama'];
  const _modelIsVision = !!_model && _VISION_PATTERNS.some(p => _model.includes(p));
  const _hasLlmCtx = !!(_llmCtx && (_llmCtx.full_prompt || _llmCtx.system_prompt || _llmCtx.total));
  const _hasLlmModel = !!_d.llm_model;
  const _isChatLlm = item.type === 'koan_response';
  let driver;
  if (item.type === 'user_message' || item.type === 'user_answer') {
    driver = 'user';
  } else if (_kind === 'vision' || (_modelIsVision && _hasLlmCtx)) {
    driver = 'vision';
  } else if (_hasLlmCtx || _hasLlmModel || _isChatLlm) {
    driver = 'llm';
  } else {
    driver = 'system';
  }
  const isLlmDriven = driver === 'llm' || driver === 'vision';
  const driverCls = ` ${driver}-driven`;
  const div = document.createElement('div');
  div.className = `feed-entry type-${item.type}${sel}${isBg ? ' bg-entry' : ''}${driverCls}`;
  div.id = `feed-${item.id}`;
  div.dataset.id = item.id;
  div.dataset.type = item.type;
  div.dataset.driver = driver;
  const d = item.data || {};

  let chainChip = '';
  let _derivedChain = null;
  if (item.chain && item.chain.type === 'balancer') {
    _derivedChain = _deriveParentChain(item);
    chainChip = _buildChainChip(_derivedChain || item.chain);
  } else if (item.chain && item.chain.type) {
    chainChip = _buildChainChip(item.chain);
  } else if (item.context_ref) {
    const _ref = item.context_ref;
    const _sep = _ref.indexOf('#');
    if (_sep > 0) {
      chainChip = _buildOriginChip(_ref.substring(0, _sep), _ref.substring(_sep + 1)) || '';
    }
  }

  let contextChipsHtml = '';
  let screenshotContexts = [];
  if (item.contexts && Array.isArray(item.contexts) && item.contexts.length) {
    const effChain = _derivedChain || item.chain;
    const chainKey = effChain ? `${effChain.type}#${effChain.id}` : '';
    const selfKey = d.task_id ? `task#${d.task_id}`
      : d.review_id ? `review#${d.review_id}`
        : d.entry_id ? `reflection#${d.entry_id}` : '';
    const filtered = item.contexts.filter(ctx => {
      const ctxKey = `${ctx.type}#${ctx.ref}`;
      return ctxKey !== chainKey && (!selfKey || ctxKey !== selfKey);
    });
    for (const ctx of filtered) {
      if (ctx.type === 'screenshot') screenshotContexts.push(ctx);
    }
    const chips = filtered.map(ctx => {
      const cIcon = FEED_CTX_ICONS[ctx.type] || '📎';
      const cTitle = esc(ctx.title ? _trimLabel(ctx.title) : (ctx.ref || ctx.type));
      if (ctx.type === 'screenshot') {
        return `<span class="context-chip ctx-screenshot" onclick="event.stopPropagation();_openContextPanel(${JSON.stringify(ctx).replace(/"/g, '&quot;')})">${cIcon} ${cTitle}</span>`;
      }
      if (ctx.type === 'feed' && ctx.ref) {
        return `<span class="context-chip ctx-${esc(ctx.type)}" onclick="jumpToFeedEntry(${_feedEntryJsIdArg(ctx.ref)})">${cIcon} ${cTitle}</span>`;
      }
      if (ctx.ref && (ctx.type === 'task' || ctx.type === 'reflection' || ctx.type === 'review')) {
        return `<span class="context-chip ctx-${esc(ctx.type)}" onclick="jumpToOrigin('${esc(ctx.type)}','${esc(ctx.ref)}')">${cIcon} ${cTitle}</span>`;
      }
      if (ctx.type === 'file' || ctx.type === 'url' || ctx.type === 'resource') {
        return `<span class="context-chip ctx-${esc(ctx.type)}" onclick="event.stopPropagation();_openContextPanel(${JSON.stringify(ctx).replace(/"/g, '&quot;')})">${cIcon} ${cTitle}</span>`;
      }
      return `<span class="context-chip ctx-${esc(ctx.type)}">${cIcon} ${cTitle}</span>`;
    }).join('');
    if (chips) contextChipsHtml = chips;
  }

  let detailsBtn = '';
  {
    const _eType = d.task_id ? 'tasks' : d.review_id ? 'reviews' : d.entry_id ? 'reflections' : null;
    const _eId = d.task_id || d.review_id || d.entry_id;
    if (_eType && _eId && typeof entityMgr !== 'undefined') {
      const detailsCfg = _feedDisplayUiSection('details');
      const detailsTitle = detailsCfg.open_title || 'Открыть подробности';
      const detailsLabel = detailsCfg.open_label || 'Подробнее →';
      detailsBtn = `<span class="feed-details-btn" onclick="event.stopPropagation(); entityMgr.openEntity('${_eType}', ${_eId})" title="${esc(detailsTitle)}">${esc(detailsLabel)}</span>`;
    }
  }

  const bodyHtml = item.body ? renderMarkdown(item.body) : '';
  let titleHtml = '';
  if (item.title && !_feedTitleRepeatsBody(item, bodyHtml)) {
    const t = item.title;
    if (t.length > 80) {
      const uid = 'tt_' + item.id;
      titleHtml = `<div class="feed-title feed-title-long" id="${uid}">
        <span class="feed-title-text">${esc(t.substring(0, 80))}…</span>
        <span class="feed-title-full" hidden>${esc(t)}</span>
        <button class="feed-title-toggle" onclick="event.stopPropagation();_toggleTitle('${uid}')">▼</button>
      </div>`;
    } else {
      titleHtml = `<div class="feed-title">${esc(t)}</div>`;
    }
  }

  let line3Html = '';
  {
    const parts = [];
    const ragCfg = _feedDisplayUiSection('rag_badges');
    const ragIndexed = ragCfg.indexed || {};
    const ragSkipped = ragCfg.skipped || {};
    if (d.rag_indexed) {
      parts.push(`<span class="rag-badge rag-yes" title="${esc(ragIndexed.title || 'Проиндексировано в RAG')}">${esc(ragIndexed.label || '🧠 RAG ✓')}</span>`);
    } else if (d.rag_indexed === false) {
      parts.push(`<span class="rag-badge rag-no" title="${esc(ragSkipped.title || 'Не индексируется')}">${esc(ragSkipped.label || '🧠 —')}</span>`);
    }
    const semTags = item.semantic_tags || d.semantic_tags || [];
    if (semTags.length) {
      parts.push(semTags.map(t =>
        `<span class="semantic-tag" onclick="event.stopPropagation();feedFilterBySemanticTag('${esc(t)}')">${esc(t)}</span>`
      ).join(''));
    }
    const summaryShort = d.summary_short || item.summary_short || '';
    if (summaryShort) {
      const bodyStart = (item.body || '').substring(0, summaryShort.length + 5).replace(/[…\s]+$/g, '');
      const isBodyPrefix = bodyStart && summaryShort.replace(/[…\s]+$/g, '').startsWith(bodyStart.substring(0, Math.min(bodyStart.length, 50)));
      if (!isBodyPrefix) {
        parts.push(`<span class="feed-summary-short">${esc(summaryShort)}</span>`);
      }
    }
    if (parts.length) {
      line3Html = `<div class="feed-line-rag">${parts.join('')}</div>`;
    }
  }

  let line4Html = '';
  {
    const summaryMedium = d.summary_medium || item.summary_medium || '';
    if (summaryMedium && (item.body || '').length > 500) {
      const bodyStart = (item.body || '').substring(0, summaryMedium.length + 5).replace(/[…\s]+$/g, '');
      const isBodyPrefix = bodyStart && summaryMedium.replace(/[…\s]+$/g, '').startsWith(bodyStart.substring(0, Math.min(bodyStart.length, 80)));
      if (!isBodyPrefix) {
        line4Html = `<div class="feed-summary-medium">${esc(summaryMedium)}</div>`;
      }
    }
  }

  const bodyWrapped = _wrapCollapsible(bodyHtml, item.body);
  const stepsHtml = (d.steps && d.steps.length) ? _renderFeedSteps(d.steps) : '';

  let screenshotsHtml = '';
  if (screenshotContexts.length) {
    const cards = screenshotContexts.map((ctx, i) => {
      const path = ctx.ref || '';
      if (!path) return '';
      const encoded = encodeURIComponent(path.replace(/\\/g, '/'));
      const desc = ctx.title || '';
      const uid = 'sc_' + item.id + '_' + i;
      let visionBtn = '';
      if (desc) {
        visionBtn = `<div class="screenshot-vision">
          <span class="vision-resp-label" onclick="toggleAction('${uid}')">
            ${esc(_feedStepCardValue('vision_label', '👁 Vision LLM'))} <span class="action-arrow" id="${uid}_arrow">${esc(_feedStepCardValue('action_arrow_icon', '▸'))}</span>
          </span>
          <div class="action-body" id="${uid}_body">
            <div class="vision-resp-text">${esc(desc)}</div>
          </div>
        </div>`;
      }
      return `<div class="screenshot-card">
        <a href="/api/data/file?path=${encoded}" target="_blank" class="screenshot-chip-link">
          <img src="/api/data/file?path=${encoded}" class="screenshot-thumb" alt="screenshot"
               onerror="this.parentElement.style.display='none'" loading="lazy">
        </a>
        ${visionBtn}
      </div>`;
    }).join('');
    if (cards) screenshotsHtml = `<div class="screenshot-cards">${cards}</div>`;
  } else if (!isLlmDriven && Array.isArray(d.screenshots) && d.screenshots.length) {
    const thumbs = d.screenshots.map(p => {
      if (!p) return '';
      const encoded = encodeURIComponent(p.replace(/\\/g, '/'));
      return `<a href="/api/data/file?path=${encoded}" target="_blank" class="screenshot-chip-link">
        <img src="/api/data/file?path=${encoded}" class="screenshot-thumb" alt="screenshot"
             onerror="this.parentElement.style.display='none'" loading="lazy">
      </a>`;
    }).join('');
    if (thumbs) screenshotsHtml = `<div class="screenshot-chips">${thumbs}</div>`;
  }

  const llmContextHtml = _buildLlmContext(item);

  let tagsHtml = '';
  if (item.tags && item.tags.length) {
    const chips = item.tags.map(t => {
      const active = _activeTagFilter === t ? ' active' : '';
      return `<span class="feed-tag${active}" onclick="feedFilterByTag('${esc(t)}')">${esc(t)}</span>`;
    }).join('');
    tagsHtml = `<div class="feed-tags">${chips}</div>`;
  }

    div.innerHTML = `<label class="feed-check-label"><input type="checkbox" class="feed-check"
      ${feed.selectedIds.has(item.id) ? 'checked' : ''} onchange="toggleFeedSelect(${itemIdArg},this.checked)"></label>
    <div class="feed-icon">${icon}</div>
    <div class="feed-main">
      <div class="feed-meta">
        <span class="feed-type-badge ${item.type}">${label}</span>
        ${(() => {
          if (driver === 'user') return '';
          if (driver === 'vision') return '<span class="feed-driver-badge vision" title="Запись создана vision-LLM (распознаёт изображение)">👁 vision</span>';
          if (driver === 'llm') return '<span class="feed-driver-badge llm" title="Запись создана текстовым LLM-вызовом">🧠 LLM</span>';
          return '<span class="feed-driver-badge system" title="Системное действие без участия LLM">⚙ система</span>';
        })()}
        ${(() => { const c=(d&&(d.contour||(d.classification&&d.classification.contour)))||''; if(c==='conscious') return '<span class="feed-contour-badge conscious" title="Сознательный контур: видимая работа Коана">🌞 conscious</span>'; if(c==='subconscious') return '<span class="feed-contour-badge subconscious" title="Подсознательный контур: фоновая инфраструктура">🌙 subconscious</span>'; return ''; })()}
        ${_sourceChip(item)}
        ${chainChip}
        ${contextChipsHtml}
        <span class="feed-time">${item.time || ''}</span>
      </div>
      ${titleHtml}
      ${line3Html}
      ${line4Html}
      ${bodyWrapped}
      ${stepsHtml}
      ${screenshotsHtml}
      ${llmContextHtml}
      ${tagsHtml}
      ${_buildEntityDataSection(item)}
      ${detailsBtn}
    </div>`;
  _feedAttachDensity(div, item, label);
  return div;
}

function _wrapCollapsible(bodyHtml, rawText) {
  if (!bodyHtml) return '';
  const text = rawText || '';
  const lineCount = text.split('\n').length;
  const isLong = lineCount > FEED_COLLAPSE_LINES || text.length > FEED_COLLAPSE_CHARS;
  if (!isLong) {
    return `<div class="feed-body-text">${bodyHtml}</div>`;
  }
  const uid = 'col_' + Math.random().toString(36).substring(2, 8);
  const collapseCfg = _feedDisplayUiSection('collapse');
  const info = lineCount > FEED_COLLAPSE_LINES
    ? `${lineCount} ${collapseCfg.line_count_suffix || 'строк'}`
    : _formatLen(text.length);
  return `<div class="feed-body-collapsible collapsed" id="${uid}_wrap">
    <div class="feed-body-text">${bodyHtml}</div>
  </div>
  <button class="feed-collapse-toggle" onclick="toggleCollapse('${uid}')">
    ${_feedCollapseButtonHtml(info)}
  </button>`;
}

function toggleCollapse(uid) {
  const wrap = document.getElementById(uid + '_wrap');
  const btn = wrap?.nextElementSibling;
  if (!wrap || !btn) return;
  const collapsed = wrap.classList.toggle('collapsed');
  btn.classList.toggle('expanded', !collapsed);
  if (collapsed) {
    btn.innerHTML = _feedCollapseButtonHtml(_formatLen(wrap.textContent.length));
  } else {
    btn.innerHTML = _feedCollapseCloseHtml();
  }
}

function _formatLen(n) { return feedFmtLen(n); }

function _buildLlmContext(item) {
  const d = item.data || {};
  const llm = d.llm_context;
  const llmCfg = _feedDisplayUiSection('llm_context');
  const secondsSuffix = llmCfg.seconds_suffix || 'с';
  const tokensSuffix = llmCfg.tokens_suffix || ' tok';
  const ragChunksSuffix = llmCfg.rag_chunks_suffix || ' фрагм.';

  const parts = [];
  const bodyLen = (item.body || '').length;
  if (bodyLen > 0) parts.push({icon: _feedLlmIcon('answer', '📝'), label: _feedLlmLabel('answer', 'ответ'), value: _formatLen(bodyLen)});
  if (d.steps && d.steps.length) parts.push({icon: _feedLlmIcon('steps', '🔧'), label: _feedLlmLabel('steps', 'шагов'), value: d.steps.length});
  if (d.model) parts.push({icon: _feedLlmIcon('model', '🤖'), label: _feedLlmLabel('model', 'модель'), value: d.model});
  if (d.duration_s) parts.push({icon: _feedLlmIcon('duration', '⏱'), label: _feedLlmLabel('duration', 'время'), value: d.duration_s.toFixed(1) + secondsSuffix});

  let fullPrompt = '';
  if (llm && typeof llm === 'object') {
    if (llm.rag_mode) parts.push({icon: _feedLlmIcon('mode', '🎯'), label: _feedLlmLabel('mode', 'режим'), value: llm.rag_mode});
    if (llm.system_prompt) parts.push({icon: _feedLlmIcon('system', '⚙️'), label: _feedLlmLabel('system', 'system'), value: _formatLen(llm.system_prompt)});
    if (llm.tools) parts.push({icon: _feedLlmIcon('tools', '🔨'), label: _feedLlmLabel('tools', 'tools'), value: _formatLen(llm.tools)});
    if (llm.resources) parts.push({icon: _feedLlmIcon('resources', '📁'), label: _feedLlmLabel('resources', 'ресурсы'), value: _formatLen(llm.resources)});
    if (llm.rag) parts.push({icon: _feedLlmIcon('rag', '🧠'), label: _feedLlmLabel('rag', 'RAG'), value: _formatLen(llm.rag)});
    if (llm.task_intel) parts.push({icon: _feedLlmIcon('context', '📊'), label: _feedLlmLabel('context', 'контекст'), value: _formatLen(llm.task_intel)});
    if (llm.few_shot) parts.push({icon: _feedLlmIcon('examples', '📚'), label: _feedLlmLabel('examples', 'примеры'), value: _formatLen(llm.few_shot)});
    const total = llm.total || (llm.system_prompt || 0) + (llm.tools || 0) + (llm.resources || 0)
      + (llm.rag || 0) + (llm.task_intel || 0) + (llm.few_shot || 0) + (llm.style || 0) + (llm.custom || 0);
    if (total > 0) parts.push({icon: _feedLlmIcon('total', '📦'), label: _feedLlmLabel('total', 'всего'), value: _formatLen(total)});
    if (llm.num_ctx) parts.push({icon: _feedLlmIcon('ctx_window', '🪟'), label: _feedLlmLabel('ctx_window', 'ctx'), value: llm.num_ctx.toLocaleString()});
    if (llm.instruction_budget) parts.push({icon: _feedLlmIcon('budget', '💰'), label: _feedLlmLabel('budget', 'бюджет'), value: llm.instruction_budget.toLocaleString() + tokensSuffix});
    if (llm.full_prompt) fullPrompt = llm.full_prompt;
  } else {
    if (d.context_chars) parts.push({icon: _feedLlmIcon('context', '📊'), label: _feedLlmLabel('context', 'контекст'), value: _formatLen(d.context_chars)});
    if (d.prompt_chars) parts.push({icon: _feedLlmIcon('prompt', '💬'), label: _feedLlmLabel('prompt', 'промпт'), value: _formatLen(d.prompt_chars)});
    if (d.system_chars) parts.push({icon: _feedLlmIcon('system_chars', '⚙️'), label: _feedLlmLabel('system_chars', 'системный'), value: _formatLen(d.system_chars)});
    if (d.total_tokens) parts.push({icon: _feedLlmIcon('tokens', '🔢'), label: _feedLlmLabel('tokens', 'токенов'), value: d.total_tokens.toLocaleString()});
    if (d.rag_chunks) parts.push({icon: _feedLlmIcon('rag', '🧠'), label: _feedLlmLabel('rag', 'RAG'), value: d.rag_chunks + ragChunksSuffix});
  }

  if (parts.length === 0 && !fullPrompt) return '';

  const uid = 'lc_' + (item.id || Math.random().toString(36).substring(2, 8));
  const chips = parts.map(p =>
    `<span class="stat-icon">${p.icon}</span><span class="stat-value">${esc(String(p.value))}</span> <span class="stat-label">${esc(p.label)}</span>`
  ).join('<span class="stat-sep"></span>');

  let promptSection = '';
  if (fullPrompt) {
    promptSection = `<div class="llm-prompt-detail" id="${uid}_detail" hidden>
      <div class="llm-prompt-header">${esc(llmCfg.full_prompt_header || '⚙️ Полный контекст LLM')} (${_formatLen(fullPrompt.length)})</div>
      <pre class="llm-prompt-text">${esc(fullPrompt)}</pre>
    </div>`;
  }

  const expandHint = esc(llmCfg.expand_hint || '▼ промпт');
  return `<div class="feed-llm-context" onclick="toggleLlmPrompt('${uid}')">${chips}${fullPrompt ? `<span class="llm-expand-hint">${expandHint}</span>` : ''}</div>${promptSection}`;
}

function toggleLlmPrompt(uid) {
  const detail = document.getElementById(uid + '_detail');
  if (!detail) return;
  detail.hidden = !detail.hidden;
}

function toggleContextStats(uid) {
  const detail = document.getElementById(uid + '_detail');
  if (detail) detail.classList.toggle('open');
}

function _toggleTitle(uid) {
  const wrap = document.getElementById(uid);
  if (!wrap) return;
  const short = wrap.querySelector('.feed-title-text');
  const full = wrap.querySelector('.feed-title-full');
  const btn = wrap.querySelector('.feed-title-toggle');
  if (!short || !full) return;
  const expanded = !full.hidden;
  short.hidden = !expanded;
  full.hidden = expanded;
  if (btn) btn.textContent = expanded ? '▼' : '▲';
}
