// ═══════════════════════════════════════════════════
//  Feed composition root: load + top-level render
//  Entry rendering lives in feed_entry.js
//  Streaming/topic logic lives in feed_stream.js
//  Shared constants live in feed_shared.js
// ═══════════════════════════════════════════════════

// Shared tag filter state used by entry and topic helpers.
let _activeTagFilter = null;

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
      <div style="font-size:56px">${esc(emptyState.icon || '🧠')}</div>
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

function _feedUpdateSentinel() {
  const el = document.getElementById('messages');
  if (!el) return;
  let sentinel = document.getElementById('feed-load-sentinel');
  if (feed.hasMore) {
    if (!sentinel) {
      sentinel = document.createElement('div');
      sentinel.id = 'feed-load-sentinel';
      sentinel.className = 'feed-load-sentinel';
      sentinel.innerHTML = '<span class="feed-load-spinner"></span>';
      el.insertBefore(sentinel, el.firstChild);
    }
  } else {
    if (sentinel) sentinel.remove();
  }
}

function _feedSentinelSetLoading(active) {
  const sentinel = document.getElementById('feed-load-sentinel');
  if (!sentinel) return;
  if (active) sentinel.classList.add('loading');
  else sentinel.classList.remove('loading');
}