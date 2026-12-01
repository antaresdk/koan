// ═══════════════════════════════════════════════════
//  Feed composition root: load + top-level render
//  Entry rendering lives in feed_entry.js
//  Streaming/topic logic lives in feed_stream.js
//  Load-more sentinel DOM lives in feed_sentinel.js
//  Shared constants live in feed_shared.js
// ═══════════════════════════════════════════════════

// Shared tag filter state used by entry and topic helpers.
let _activeTagFilter = null;

const FEED_DENSITY_KEY = 'koan.feed.density';
const FEED_SCROLL_KEY = 'koan.feed.scroll';
let _feedDensity = 'expanded';
let _feedReloadScroll = null;

const _feedReadPreference = () => {
  try { return localStorage.getItem(FEED_DENSITY_KEY) === 'dense' ? 'dense' : 'expanded'; }
  catch (_) { return 'expanded'; }
};

const _feedApplyDensity = (mode, save = false) => {
  if (mode !== 'dense' && mode !== 'expanded') return;
  const list = document.getElementById('messages');
  if (!list) return;
  const oldTop = list.scrollTop;
  const atBottom = list.scrollHeight - list.clientHeight - oldTop < 3;
  const anchor = Array.from(list.children).find(child => child.getBoundingClientRect().bottom > list.getBoundingClientRect().top);
  const anchorTop = anchor ? anchor.getBoundingClientRect().top - list.getBoundingClientRect().top : 0;
  _feedDensity = mode;
  list.classList.toggle('feed-dense', mode === 'dense');
  document.querySelectorAll('[data-feed-density]').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.feedDensity === mode));
  });
  if (save) {
    try { localStorage.setItem(FEED_DENSITY_KEY, mode); } catch (_) { /* private browsing */ }
  }
  // Keep the visible entry at the same point when density changes its height.
  const behavior = list.style.scrollBehavior;
  list.style.scrollBehavior = 'auto';
  if (anchor && !atBottom) list.scrollTop = oldTop + anchor.getBoundingClientRect().top - list.getBoundingClientRect().top - anchorTop;
  else if (atBottom) list.scrollTop = list.scrollHeight;
  list.style.scrollBehavior = behavior;
};

const _feedInitPresentation = () => {
  const config = typeof getUiComponentConfig === 'function' ? (getUiComponentConfig('feed_header') || {}) : {};
  const title = document.getElementById('feedHeaderTitle');
  if (title) title.textContent = config.title || 'Всё подряд';
  document.querySelectorAll('[data-feed-density]').forEach(button => {
    button.textContent = config[button.dataset.feedDensity] || (button.dataset.feedDensity === 'dense' ? 'Плотно' : 'Развёрнуто');
    button.addEventListener('click', () => _feedApplyDensity(button.dataset.feedDensity, true));
  });
  _feedApplyDensity(_feedReadPreference());
  try {
    const saved = sessionStorage.getItem(FEED_SCROLL_KEY);
    if (saved !== null) _feedReloadScroll = Math.max(0, Number(saved) || 0);
    sessionStorage.removeItem(FEED_SCROLL_KEY);
  } catch (_) { /* storage unavailable */ }
  window.addEventListener('pagehide', () => {
    const list = document.getElementById('messages');
    if (list && !list.classList.contains('channel-thread')) {
      try { sessionStorage.setItem(FEED_SCROLL_KEY, String(list.scrollTop)); } catch (_) { /* storage unavailable */ }
    }
  });
};

if (typeof document !== 'undefined') document.addEventListener('DOMContentLoaded', _feedInitPresentation);

async function feedLoad(beforeId = null) {
  if (feed.loading) return;
  // Don't overwrite channel view with feed
  if (typeof _activeChannelKey !== 'undefined' && _activeChannelKey !== null) return;
  feed.loading = true;
  _feedSentinelSetLoading(true);
  try {
    const url = beforeId != null
      ? `/api/feed?before_id=${beforeId}&limit=25`
      : '/api/feed?limit=20';
    const response = await fetch(url);
    const data = await response.json();
    feed.hasMore = data.has_more;
    if (beforeId != null) {
      feed.items = [...data.items, ...feed.items];
      feedRenderPrepend(data.items);
    } else {
      feed.items = data.items;
      feedRenderAll();
      _checkPendingResponse();
    }
  } catch (error) {
    console.error('feedLoad', error);
  }
  feed.loading = false;
  _feedSentinelSetLoading(false);
}

function feedRenderAll() {
  const el = document.getElementById('messages');
  el.innerHTML = '';
  if (!feed.items.length) {
    const emptyState = typeof getUiComponentConfig === 'function'
      ? (getUiComponentConfig('feed_empty_state') || {})
      : {};
    el.innerHTML = `<div class="feed-empty">
      <div class="feed-empty-symbol">${esc(emptyState.icon || '🧠')}</div>
      <h2>${esc(emptyState.title || 'Привет, я Koan')}</h2>
      <p>${esc(emptyState.body || 'AI-сознание. Спрашивай о чём угодно, дай задачу или просто наблюдай за моими мыслями.')}</p>
    </div>`;
    return;
  }
  const frag = document.createDocumentFragment();
  for (const item of feed.items) {
    const entry = createFeedEntry(item);
    entry.classList.add('new-entry');
    frag.appendChild(entry);
  }
  el.appendChild(frag);
  _feedUpdateSentinel();
  if (_feedReloadScroll !== null) {
    const savedTop = _feedReloadScroll;
    const restore = () => {
      const behavior = el.style.scrollBehavior;
      el.style.scrollBehavior = 'auto';
      el.scrollTop = savedTop;
      el.style.scrollBehavior = behavior;
    };
    restore();
    requestAnimationFrame(restore);
    setTimeout(restore, 250);
    _feedReloadScroll = null;
    return;
  }
  if (!_scrollToHash()) {
    // Initial cold-start render: force scroll to bottom across multiple ticks
    // to defeat browser/WebView scroll restoration and async image/layout reflows
    // that happen after the first paint.
    autoScrollEnabled = true;
    const forceBottom = () => { el.scrollTop = el.scrollHeight; };
    forceBottom();
    requestAnimationFrame(forceBottom);
    setTimeout(forceBottom, 80);
    setTimeout(forceBottom, 250);
    setTimeout(forceBottom, 600);
    setTimeout(forceBottom, 1500);
  }
}

function feedRenderPrepend(items) {
  const el = document.getElementById('messages');
  const sentinel = document.getElementById('feed-load-sentinel');
  const oldH = el.scrollHeight;
  const frag = document.createDocumentFragment();
  for (const item of items) {
    const entry = createFeedEntry(item);
    entry.classList.add('new-entry');
    frag.appendChild(entry);
  }
  // Insert items after the sentinel (keep sentinel pinned at top)
  const insertBefore = sentinel ? sentinel.nextSibling : el.firstChild;
  el.insertBefore(frag, insertBefore);
  if (!feed.hasMore && sentinel) sentinel.remove();
  el.scrollTop += el.scrollHeight - oldH;
}
