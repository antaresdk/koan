// ═══════════════════════════════════════════════════
//  Context chips management
// ═══════════════════════════════════════════════════

function updateContextArea() {
  const area = document.getElementById('contextArea');
  area.innerHTML = '';
  let hasAny = false;
  const contextCfg = typeof getUiComposerContextConfig === 'function'
    ? (getUiComposerContextConfig() || {})
    : {};
  const removeTitle = contextCfg.remove_title || 'Убрать';
  const removeIcon = contextCfg.remove_icon || '✕';
  const imageIcon = contextCfg.image_icon || '🖼';
  const imageLabel = contextCfg.image_label || 'Изображение';
  const feedIcon = contextCfg.feed_icon || '💬';
  const feedLabel = contextCfg.feed_label || 'Контекст';
  const textIcon = contextCfg.text_icon || '📋';
  const textLabel = contextCfg.text_label || 'Текст';
  const feedCaption = feedIcon ? `${esc(feedIcon)} ${esc(feedLabel)}` : esc(feedLabel);
  const imageCaption = imageIcon ? `${esc(imageIcon)} ${esc(imageLabel)}` : esc(imageLabel);
  const textCaption = textIcon ? `${esc(textIcon)} ${esc(textLabel)}` : esc(textLabel);
  // Feed entry chips
  for (const id of feed.selectedIds) {
    hasAny = true;
    const el = document.querySelector(`.feed-entry[data-id="${id}"]`);
    const title = el ? (el.querySelector('.feed-title')?.textContent || el.querySelector('.feed-body-text')?.textContent?.substring(0,60) || `#${id}`) : `#${id}`;
    const chip = document.createElement('span');
    chip.className = 'ctx-attached';
    chip.innerHTML = `<span class="ctx-chip-label" onclick="scrollToFeedEntry(${id})">${feedCaption}: ${esc(title.substring(0,50))}</span><button class="ctx-chip-x" onclick="event.stopPropagation(); removeFeedContext(${id})" title="${esc(removeTitle)}">${esc(removeIcon)}</button>`;
    area.appendChild(chip);
  }
  // Attached context chips (multiple)
  for (const ctx of _attachedCtx) {
    hasAny = true;
    const chip = document.createElement('span');
    chip.className = 'ctx-attached';
    let preview;
    if (ctx.type === 'image') {
      preview = `<img class="ctx-chip-thumb" src="${ctx.dataUrl}"> ${imageCaption}`;
    } else {
      preview = `${textCaption}: ${esc(ctx.preview)}`;
    }
    const cid = ctx.id;
    chip.innerHTML = `<span class="ctx-chip-label" onclick="viewAttachedContext(${cid})">${preview}</span><button class="ctx-chip-x" onclick="event.stopPropagation(); removeAttachedContext(${cid})" title="${esc(removeTitle)}">${esc(removeIcon)}</button>`;
    area.appendChild(chip);
  }
  area.classList.toggle('visible', hasAny);
  updateSelectionBar();
}

function removeFeedContext(id) {
  feed.selectedIds.delete(id);
  const el = document.querySelector(`.feed-entry[data-id="${id}"]`);
  if (el) { el.classList.remove('selected'); const cb = el.querySelector('.feed-check'); if (cb) cb.checked = false; }
  updateContextArea();
}

function removeAttachedContext(cid) { _attachedCtx = _attachedCtx.filter(c => c.id !== cid); updateContextArea(); }

function addAttachedContext(ctx) {
  ctx.id = ++_ctxIdCounter;
  _attachedCtx.push(ctx);
  updateContextArea();
}

function scrollToFeedEntry(id) {
  const el = document.querySelector(`.feed-entry[data-id="${id}"]`);
  if (el) { el.scrollIntoView({behavior:'smooth', block:'center'}); el.style.outline = '2px solid var(--blue)'; setTimeout(() => el.style.outline = '', 1500); }
}

async function pasteFromClipboard() {
  const pop = document.getElementById('pastePopover');
  const area = document.getElementById('pasteArea');
  if (pop.classList.contains('visible')) { closePastePopover(); return; }
  area.value = '';
  pop.classList.add('visible');
  area.focus();
}

function closePastePopover() {
  document.getElementById('pastePopover').classList.remove('visible');
  document.getElementById('pasteArea').value = '';
  document.getElementById('input').focus();
}

function confirmPasteContext() {
  const area = document.getElementById('pasteArea');
  const txt = area.value.trim();
  const composerCfg = typeof getUiChromeConfig === 'function'
    ? (getUiChromeConfig('composer') || {})
    : {};
  const pasteCfg = composerCfg.paste_popover || {};
  if (!txt) { showToast(pasteCfg.empty_warning || 'Вставьте текст через Ctrl+V', 'warning'); return; }
  addAttachedContext({type:'text', content: txt, preview: txt.substring(0,50) + (txt.length > 50 ? '…' : '')});
  closePastePopover();
}

function viewAttachedContext(cid) {
  const ctx = _attachedCtx.find(c => c.id === cid);
  if (!ctx) return;
  const body = document.getElementById('ctxModalBody');
  if (ctx.type === 'image') {
    body.innerHTML = `<img src="${ctx.dataUrl}">`;
  } else {
    body.textContent = ctx.content;
  }
  document.getElementById('ctxModal').classList.add('visible');
}

function closeContextModal() { document.getElementById('ctxModal').classList.remove('visible'); }

function sendTip(el) { document.getElementById('input').value = el.textContent; send(); }
