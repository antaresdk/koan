// Presentation only: the original entry body and its actions remain in place.
const _feedDensityOpenIds = new Set();

function _feedAttachDensity(entry, item, label) {
  // Questions without a current decision DTO stay fully readable. Live ask_user
  // is rendered separately and must never be hidden by the density preference.
  if (['user_message', 'user_answer', 'user_request', 'channel_message'].includes(item.type)) return;
  const data = item.data || {};
  const background = (data.contour || data.classification?.contour) === 'subconscious';
  const key = String(item.id);
  entry.classList.add('feed-density-eligible');
  entry.classList.toggle('feed-density-background', background);
  const main = entry.querySelector('.feed-main');
  main.id = `feed-content-${item.id}`;
  const toggle = document.createElement('button');
  toggle.type = 'button';
  toggle.className = 'feed-density-toggle';
  toggle.setAttribute('aria-controls', main.id);
  const addText = (className, text) => {
    const span = document.createElement('span');
    span.className = className;
    span.textContent = text;
    toggle.appendChild(span);
    return span;
  };
  addText('feed-density-label', background ? 'Фон' : item.type === 'koan_response' ? 'Koan' : label).title = label;
  const preview = data.summary_short || item.summary_short || item.title || item.body || label;
  addText('feed-density-copy', String(preview).replace(/\s+/g, ' '));
  const tags = item.semantic_tags || data.semantic_tags || item.tags || [];
  if (Array.isArray(tags) && typeof tags[0] === 'string') addText('feed-density-chip', tags[0]);
  const time = String(item.time || '');
  const clock = time.match(/\b\d{2}:\d{2}\b/);
  addText('feed-density-time', clock ? clock[0] : time).title = time;
  const update = () => {
    const open = _feedDensityOpenIds.has(key);
    entry.classList.toggle('feed-density-open', open);
    toggle.setAttribute('aria-expanded', String(open));
    toggle.setAttribute('aria-label', `${open ? 'Свернуть' : 'Раскрыть'} запись: ${preview}`);
  };
  toggle.addEventListener('click', () => {
    if (_feedDensityOpenIds.has(key)) _feedDensityOpenIds.delete(key);
    else {
      _feedDensityOpenIds.add(key);
      // Bound presentation memory in a long-running feed; no state is persisted.
      if (_feedDensityOpenIds.size > 1000) _feedDensityOpenIds.delete(_feedDensityOpenIds.values().next().value);
    }
    update();
  });
  entry.insertBefore(toggle, main);
  update();
}
