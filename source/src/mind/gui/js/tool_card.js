// Tool card: description, arguments, layer and calls of a tool; for a plugin Koan created, its
// code and the button that makes it base (ARCH-3437 С10, owner's word 2026-11-13).
// Server: GET /api/tools/card?name=…, POST /api/tools/promote.

function _toolCardText() {
  const shell = (typeof getUiChromeConfig === 'function' && getUiChromeConfig('shell')) || {};
  return shell.tool_card || {};
}

function _toolCardFormat(template, values) {
  return String(template || '').replace(/\{(\w+)\}/g, (_, key) => String(values[key] ?? ''));
}

function _toolCardArgs(args, text) {
  const names = Object.keys(args || {});
  if (!names.length) return `<p class="tool-card-muted">${esc(text.no_args || '')}</p>`;
  return `<ul class="tool-card-args">${names.map(name => {
    const arg = args[name];
    const about = typeof arg === 'string' ? arg : (arg && (arg.description || arg.type)) || '';
    return `<li><code>${esc(name)}</code> — ${esc(about)}</li>`;
  }).join('')}</ul>`;
}

function _toolCardPromotion(card, text) {
  const promotion = card.promotion;
  if (!promotion) return '';
  const files = (promotion.files || []).map(file => `
      <details class="tool-card-file">
        <summary>${esc(file.path)} · ${Number(file.bytes) || 0} B</summary>
        <pre>${esc(file.text == null ? '' : file.text)}</pre>
      </details>`).join('');
  const reason = promotion.reason ? (text.reasons || {})[promotion.reason] || promotion.reason : '';
  return `<section class="tool-card-promotion">
      <div class="modal-hint">${esc(text.promote_intro || '')}</div>
      <label>${esc(text.code || '')}</label>${files}
      ${reason ? `<div class="modal-hint tool-card-reason">${esc(reason)}</div>` : ''}
      <div class="modal-actions">
        <button class="btn btn-primary" data-act="promote" ${promotion.can_promote ? '' : 'disabled'}>${esc(text.promote || '')}</button>
      </div>
    </section>`;
}

function _renderToolCard(modal, card) {
  const text = _toolCardText();
  const layers = text.layers || {};
  const calls = card.call_count == null ? null
    : card.call_count ? _toolCardFormat(text.calls_value, {count: card.call_count, last: card.last_called || ''})
    : (text.never_called || '');
  modal.innerHTML = `<div class="modal-body tool-card" role="dialog" aria-modal="true">
      <h3><code>${esc(card.name)}</code></h3>
      <p class="tool-card-description">${esc(card.description || '')}</p>
      <label>${esc(text.layer || '')}</label><p>${esc(layers[card.layer] || card.layer || '')}</p>
      ${calls != null ? `<label>${esc(text.calls || '')}</label><p>${esc(calls)}</p>` : ''}
      ${card.file ? `<label>${esc(text.file || '')}</label><p><code>${esc(card.file)}</code></p>` : ''}
      <label>${esc(text.args || '')}</label>${_toolCardArgs(card.args, text)}
      ${_toolCardPromotion(card, text)}
      <div class="modal-actions">
        <button class="btn btn-default" data-act="close">${esc(text.close || '')}</button>
      </div>
    </div>`;
}

async function _loadToolCard(modal, name) {
  const response = await fetch(`/api/tools/card?name=${encodeURIComponent(name)}`);
  const card = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(card.error || String(response.status));
  modal._toolCard = card;
  _renderToolCard(modal, card);
}

async function _promoteTool(modal) {
  const text = _toolCardText();
  const card = modal._toolCard;
  if (!card || !card.promotion) return;
  try {
    const response = await fetch('/api/tools/promote', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: card.name, digest: card.promotion.digest}),
    });
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) {
      const reason = (text.reasons || {})[answer.error];
      if (typeof showToast === 'function') showToast(reason || text.error || '', 'error');
    } else if (typeof showToast === 'function') {
      showToast(`${text.promoted || ''}: ${(answer.written || []).join(', ')}`, 'success');
    }
  } catch (error) {
    if (typeof showToast === 'function') showToast(text.error || '', 'error');
  }
  if (modal.isConnected) await _loadToolCard(modal, card.name).catch(() => {});
}

async function openToolCard(name) {
  document.getElementById('toolCardModal')?.remove();
  const modal = document.createElement('div');
  modal.id = 'toolCardModal';
  modal.className = 'mgr-modal';
  modal.addEventListener('click', event => {
    if (event.target === modal) { modal.remove(); return; }
    const button = event.target.closest('button[data-act]');
    if (!button || button.disabled) return;
    if (button.dataset.act === 'close') { modal.remove(); return; }
    if (button.dataset.act === 'promote') {
      button.disabled = true;
      _promoteTool(modal);
    }
  });
  document.body.appendChild(modal);
  try {
    await _loadToolCard(modal, name);
  } catch (error) {
    modal.remove();
    if (typeof showToast === 'function') showToast(_toolCardText().error || '', 'error');
  }
}
