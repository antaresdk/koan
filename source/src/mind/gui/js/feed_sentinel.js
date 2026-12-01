// ═══════════════════════════════════════════════════
//  Feed load-more sentinel: pagination affordance DOM
//  Composition root (feedLoad / feedRenderAll / feedRenderPrepend)
//  lives in feed.js; the scroll binding that fires load-more
//  (IntersectionObserver + MutationObserver) lives in events.js.
//  Styling: css/chat.css → .feed-load-sentinel
// ═══════════════════════════════════════════════════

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
