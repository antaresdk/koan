// ═══════════════════════════════════════════════════
//  Feed entry details, origin navigation, and selection helpers
// ═══════════════════════════════════════════════════

let _activeSemanticTagFilter = null;

const _feedIdEquals = (left, right) => String(left ?? '') === String(right ?? '');

const _feedJsIdArg = value => {
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return JSON.stringify(String(value ?? '')).replace(/"/g, '&quot;');
};

const _feedEntryElementById = id => Array.from(document.querySelectorAll('.feed-entry[data-id]'))
  .find(el => _feedIdEquals(el.dataset.id, id));

function feedFilterBySemanticTag(tag) {
  if (_activeSemanticTagFilter === tag) {
    _activeSemanticTagFilter = null;
    document.querySelectorAll('.semantic-tag.active').forEach(el => el.classList.remove('active'));
    feedReload();
    return;
  }
  _activeSemanticTagFilter = tag;
  document.querySelectorAll('.semantic-tag').forEach(el => {
    el.classList.toggle('active', el.textContent.trim() === tag);
  });
  document.querySelectorAll('.feed-entry').forEach(el => {
    const id = el.dataset.id;
    const item = feed.items.find(i => String(i.id) === String(id));
    if (!item) return;
    const semTags = item.semantic_tags || (item.data && item.data.semantic_tags) || [];
    el.style.display = semTags.includes(tag) ? '' : 'none';
  });
}

function _openContextPanel(ctx) {
  let existing = document.getElementById('context-detail-panel');
  if (existing) existing.remove();

  const panel = document.createElement('div');
  panel.id = 'context-detail-panel';
  panel.className = 'context-detail-panel';

  let content = '';
  const ctxType = ctx.type || 'unknown';
  const ctxTitle = ctx.title || ctx.ref || ctxType;
  const panelCfg = _feedDisplayUiSection('context_panel');
  const closeLabel = panelCfg.close_label || 'Назад';
  const closeBtn = `<button class="cdp-close" onclick="document.getElementById('context-detail-panel').remove()" title="${esc(closeLabel)}"><span style="font-size:16px;line-height:1">←</span> ${esc(closeLabel)}</button>`;

  if (ctxType === 'screenshot') {
    const path = ctx.ref || '';
    const encoded = encodeURIComponent(path.replace(/\\/g, '/'));
    content = `<div class="cdp-header">
        <span class="cdp-title">📸 ${esc(ctxTitle)}</span>
        ${closeBtn}
      </div>
      <div class="cdp-body">
        <img src="/api/data/file?path=${encoded}" class="cdp-screenshot"
             alt="screenshot" onerror="this.alt='${esc(panelCfg.screenshot_load_error || 'Не удалось загрузить')}'">
        ${ctx.title ? `<div class="cdp-description">${esc(ctx.title)}</div>` : ''}
        <div class="cdp-path">${esc(path)}</div>
      </div>`;
  } else if (ctxType === 'url') {
    const url = ctx.ref || '';
    const meta = ctx.meta || {};
    content = `<div class="cdp-header">
        <span class="cdp-title">🔗 ${esc(ctxTitle)}</span>
        ${closeBtn}
      </div>
      <div class="cdp-body">
        <a href="${esc(url)}" target="_blank" class="cdp-url">${esc(url)}</a>
        ${meta.domain ? `<div class="cdp-meta">${esc(panelCfg.domain_label || 'Домен:')} ${esc(meta.domain)}</div>` : ''}
        ${ctx.title ? `<div class="cdp-description">${esc(ctx.title)}</div>` : ''}
      </div>`;
  } else if (ctxType === 'file') {
    content = `<div class="cdp-header">
        <span class="cdp-title">📄 ${esc(ctxTitle)}</span>
        ${closeBtn}
      </div>
      <div class="cdp-body">
        <div class="cdp-path">${esc(ctx.ref || '')}</div>
        ${ctx.title ? `<div class="cdp-description">${esc(ctx.title)}</div>` : ''}
      </div>`;
  } else if (ctxType === 'resource') {
    const meta = ctx.meta || {};
    content = `<div class="cdp-header">
        <span class="cdp-title">🌐 ${esc(ctxTitle)}</span>
        ${closeBtn}
      </div>
      <div class="cdp-body">
        ${ctx.ref ? `<div class="cdp-path">${esc(ctx.ref)}</div>` : ''}
        ${meta.entity_type ? `<div class="cdp-meta">${esc(panelCfg.type_label || 'Тип:')} ${esc(meta.entity_type)}</div>` : ''}
      </div>`;
  } else {
    content = `<div class="cdp-header">
        <span class="cdp-title">📎 ${esc(ctxTitle)}</span>
        ${closeBtn}
      </div>
      <div class="cdp-body">
        <div class="cdp-meta">${esc(panelCfg.type_label || 'Тип:')} ${esc(ctxType)}</div>
        ${ctx.ref ? `<div class="cdp-path">${esc(ctx.ref)}</div>` : ''}
      </div>`;
  }

  panel.innerHTML = content;
  panel.addEventListener('click', event => { if (event.target === panel) panel.remove(); });
  const escHandler = event => {
    if (event.key === 'Escape') {
      panel.remove();
      document.removeEventListener('keydown', escHandler);
    }
  };
  document.addEventListener('keydown', escHandler);

  document.body.appendChild(panel);
}

function _buildEntityDataSection(item) {
  const d = item.data || {};
  const extraKeys = Object.keys(d).filter(k => !FEED_SKIP_DATA.has(k) && d[k] != null && d[k] !== '');
  if (extraKeys.length === 0) return '';

  const uid = 'ed_' + (item.id || Math.random().toString(36).substring(2, 8));
  const rows = extraKeys.map(k => {
    let val = d[k];
    if (typeof val === 'object') val = JSON.stringify(val, null, 2);
    else val = String(val);
    if (val.length > 200) {
      const subUid = uid + '_' + k;
      const collapseCfg = _feedDisplayUiSection('collapse');
      return `<div class="ctx-row" style="flex-direction:column;gap:2px">
        <span style="font-weight:500;color:var(--text-dim)">${esc(k)}</span>
        <div class="feed-body-collapsible collapsed" id="${subUid}_wrap" style="font-size:12px;font-family:Consolas,monospace;color:var(--text-dim);white-space:pre-wrap;word-break:break-word">
          ${esc(val)}
        </div>
        <button class="feed-collapse-toggle" onclick="event.stopPropagation();toggleCollapse('${subUid}')" style="font-size:11px">
          <span class="chevron">▼</span> ${esc(collapseCfg.expand_label || 'Показать полностью')} (${_formatLen(val.length)})
        </button>
      </div>`;
    }
    return `<div class="ctx-row"><span style="font-weight:500;color:var(--text-dim)">${esc(k)}</span><span class="ctx-val">${esc(val)}</span></div>`;
  }).join('');

  return `<div class="feed-context-detail" id="${uid}_wrap" style="display:none;margin-top:6px">
    ${rows}
  </div>
  <button class="feed-collapse-toggle" onclick="event.stopPropagation();_toggleEntityData('${uid}')" style="font-size:11px;color:var(--text-faint)">
    <span class="chevron">▼</span> ${esc((_feedDisplayUiSection('collapse').fields_label || 'Данные'))} (${extraKeys.length} ${esc((_feedDisplayUiSection('collapse').fields_suffix || 'полей'))})
  </button>`;
}

function _toggleEntityData(uid) {
  const wrap = document.getElementById(uid + '_wrap');
  const btn = wrap?.nextElementSibling;
  if (!wrap) return;
  const hidden = wrap.style.display === 'none';
  wrap.style.display = hidden ? 'block' : 'none';
  if (btn) btn.classList.toggle('expanded', hidden);
}

function _refMeta(type) {
  if (type === 'feed') {
    return {
      icon: '↩',
      label: id => {
        const fi = feed.items.find(f => _feedIdEquals(f.id, id));
        return fi ? _trimLabel(fi.title) : `#${id}`;
      },
    };
  }

  const originRefsCfg = _feedDisplayUiSection('origin_refs');
  const defaultOriginCfg = originRefsCfg.default || {};
  const originCfg = originRefsCfg[type] || {};
  if (originCfg.label_prefix) {
    return {
      icon: originCfg.icon || defaultOriginCfg.icon || '📎',
      label: id => `${originCfg.label_prefix}${id}`,
    };
  }
  return {
    icon: originCfg.icon || defaultOriginCfg.icon || '📎',
    label: () => originCfg.label || type,
  };
}

function _trimLabel(s) {
  if (!s) return '';
  const t = s.substring(0, 30);
  return t.length >= 30 ? t + '…' : t;
}

function _deriveParentChain(item) {
  const d = item.data || {};
  const isTask = item.type && item.type.startsWith('task_');
  const isReview = item.type && (item.type.startsWith('review_') || item.type === 'review_live');
  if (isTask) {
    if (item.context_ref) {
      const sep = item.context_ref.indexOf('#');
      if (sep > 0) {
        const rType = item.context_ref.substring(0, sep);
        const rId = item.context_ref.substring(sep + 1);
        return { type: rType, id: rId, title: '' };
      }
    }
    if (d.source === 'user') {
      const userCfg = _feedDisplayUiSection('origin_refs').user || {};
      return { type: 'user', id: null, title: userCfg.label || 'Пользователь' };
    }
    return null;
  }
  if (isReview && item.contexts && item.contexts.length) {
    const t = item.contexts[0];
    if (t && t.type && t.ref) return { type: t.type, id: t.ref, title: t.title || '' };
  }
  return null;
}

function _buildChainChip(chain) {
  const meta = _refMeta(chain.type);
  if (!meta) return '';
  const icon = meta.icon;
  const title = chain.title || (typeof meta.label === 'function' ? meta.label(chain.id) : chain.type);
  const safeTitle = esc(_trimLabel(title));
  if (!chain.id || chain.type === 'balancer' || chain.type === 'user') {
    return `<span class="origin-chip chain-${esc(chain.type)}" title="${safeTitle}">${icon} ${safeTitle}</span>`;
  }
  if (chain.type === 'feed') {
    const chainFeedItem = feed.items.find(f => _feedIdEquals(f.id, chain.id));
    return `<span class="origin-chip" onclick="jumpToFeedEntry(${_feedJsIdArg(chain.id)})" style="cursor:pointer" title="${safeTitle}">${FEED_ICONS[chainFeedItem?.type] || icon} ${safeTitle}</span>`;
  }
  return `<span class="origin-chip" data-ref-type="${esc(chain.type)}" data-ref-id="${esc(String(chain.id))}" `
       + `onclick="jumpToOrigin('${esc(chain.type)}','${esc(String(chain.id))}')" style="cursor:pointer" title="${safeTitle}">`
       + `${icon} ${safeTitle}</span>`;
}

function _buildOriginChip(refType, refId) {
  const meta = _refMeta(refType);
  if (!meta) return '';
  let icon = meta.icon;
  let label = typeof meta.label === 'function' ? meta.label(refId) : `${refType} #${refId}`;
  if (refType === 'feed') {
    const fi = feed.items.find(f => _feedIdEquals(f.id, refId));
    if (fi) icon = FEED_ICONS[fi.type] || FEED_ICONS.default || FEED_CTX_ICONS.feed || icon;
  }
  const safeLabel = esc(label);
  return `<span class="origin-chip" data-ref-type="${refType}" data-ref-id="${esc(refId)}" `
       + `onclick="jumpToOrigin('${refType}','${esc(refId)}')" title="${safeLabel}">`
       + `${icon} ${safeLabel}</span>`;
}

function jumpToOrigin(refType, refId) {
  if (refType === 'feed') {
    _highlightEntry(refId);
    return;
  }
  const dataKey = {
    reflection: 'entry_id',
    task: 'task_id',
    review: 'review_id',
    request: 'request_id',
  }[refType];

  const entityTypeMap = {
    reflection: 'reflections',
    task: 'tasks',
    review: 'reviews',
    request: 'user_requests',
  };

  if (!dataKey) return;
  const numId = +refId;
  const match = feed.items.find(fi => fi.data && +fi.data[dataKey] === numId);
  if (match) {
    _highlightEntry(match.id);
  } else {
    const entityType = entityTypeMap[refType];
    if (entityType && typeof entityMgr !== 'undefined') {
      entityMgr.openEntity(entityType, numId);
    }
  }
}

function jumpToFeedEntry(id) { _highlightEntry(id); }

function _highlightEntry(feedId) {
  const target = _feedEntryElementById(feedId);
  if (target) {
    target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    target.classList.add('highlight-origin');
    setTimeout(() => target.classList.remove('highlight-origin'), 2000);
  }
}

function _scrollToHash() {
  const hash = window.location.hash;
  if (!hash) return false;
  const m = hash.match(/^#feed-(.+)$/);
  if (!m) return false;
  const id = decodeURIComponent(m[1]);
  const target = _feedEntryElementById(id);
  if (target) {
    autoScrollEnabled = false;
    requestAnimationFrame(() => {
      const container = document.getElementById('messages');
      const containerH = container.clientHeight;
      const targetTop = target.offsetTop - container.offsetTop;
      const targetH = target.offsetHeight;
      container.scrollTop = targetTop - (containerH - targetH) / 2;
      target.classList.add('highlight-origin');
      setTimeout(() => target.classList.remove('highlight-origin'), 2500);
      setTimeout(() => { autoScrollEnabled = true; }, 5000);
    });
    return true;
  }
  return false;
}

window.addEventListener('hashchange', () => _scrollToHash());

function toggleFeedSelect(id, checked) {
  if (checked) feed.selectedIds.add(id); else feed.selectedIds.delete(id);
  const entry = _feedEntryElementById(id);
  if (entry) entry.classList.toggle('selected', checked);
  updateContextArea();
}

function clearFeedSelection() {
  feed.selectedIds.clear();
  document.querySelectorAll('.feed-check').forEach(c => c.checked = false);
  document.querySelectorAll('.feed-entry.selected').forEach(e => e.classList.remove('selected'));
  updateContextArea();
}

function updateSelectionBar() {
  const bar = document.getElementById('feedSelectionBar');
  const cnt = document.getElementById('feedSelCount');
  if (feed.selectedIds.size > 0) {
    bar.style.display = 'flex';
    cnt.textContent = feed.selectedIds.size;
  } else {
    bar.style.display = 'none';
  }
}