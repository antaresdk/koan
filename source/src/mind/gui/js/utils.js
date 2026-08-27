// ═══════════════════════════════════════════════════
//  Utilities & helpers
// ═══════════════════════════════════════════════════

function esc(str) {
  return str.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
// Keep old name for compatibility
const escapeHtml = esc;

function _markdownUiText(key, fallback) {
  const feedCfg = typeof getFeedDisplayUiConfig === 'function'
    ? (getFeedDisplayUiConfig() || {})
    : (typeof getUiComponentConfig === 'function' ? (getUiComponentConfig('feed_display_ui') || {}) : {});
  return feedCfg.markdown?.[key] || fallback;
}

function copyCode(btn) {
  const code = btn.parentElement.querySelector('code').textContent;
  navigator.clipboard.writeText(code);
  btn.textContent = _markdownUiText('copied_label', '✓');
  setTimeout(() => btn.textContent = _markdownUiText('copy_label', 'copy'), 1500);
}

function autoResize(el) { el.style.height = 'auto'; el.style.height = Math.min(el.scrollHeight, 150) + 'px'; }
function handleKey(e) { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } }

function _dialogUiConfig() {
  return typeof getUiChromeConfig === 'function'
    ? (getUiChromeConfig('dialogs') || {})
    : {};
}

function _dialogUiText(path, fallback) {
  const value = path.split('.').reduce((acc, key) => (
    acc && typeof acc === 'object' ? acc[key] : undefined
  ), _dialogUiConfig());
  return value == null || value === '' ? fallback : value;
}

function _dialogMessageHtml(message) {
  return esc(String(message ?? '')).replace(/\n/g, '<br>');
}

function showAppConfirm(message, options = {}) {
  if (typeof document === 'undefined' || !document.body) {
    return Promise.resolve(false);
  }

  const existing = document.querySelector('.app-confirm-modal');
  if (existing) existing.remove();

  const title = options.title || _dialogUiText('confirm_title', 'Подтвердите действие');
  const confirmLabel = options.confirmLabel || _dialogUiText('confirm_label', 'Продолжить');
  const cancelLabel = options.cancelLabel || _dialogUiText('cancel_label', 'Отмена');
  const modal = document.createElement('div');
  const titleId = `appConfirmTitle_${Date.now()}`;
  modal.className = 'mgr-modal app-confirm-modal';
  modal.innerHTML = `<div class="modal-body" role="dialog" aria-modal="true" aria-labelledby="${titleId}">
    <h3 id="${titleId}">${esc(String(title))}</h3>
    <div class="modal-hint" style="margin-top:0;font-size:12px;line-height:1.5;color:var(--text);white-space:normal">${_dialogMessageHtml(message)}</div>
    <div class="modal-actions">
      <button class="btn" type="button" data-dialog-action="cancel">${esc(String(cancelLabel))}</button>
      <button class="btn primary" type="button" data-dialog-action="confirm">${esc(String(confirmLabel))}</button>
    </div>
  </div>`;

  return new Promise(resolve => {
    const previousActive = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const finish = (value) => {
      window.removeEventListener('keydown', onKeyDown, true);
      modal.remove();
      if (previousActive && typeof previousActive.focus === 'function') {
        previousActive.focus();
      }
      resolve(value);
    };
    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        finish(false);
      }
    };

    modal.addEventListener('click', (event) => {
      if (event.target === modal) finish(false);
    });
    modal.querySelector('[data-dialog-action="cancel"]')?.addEventListener('click', () => finish(false));
    modal.querySelector('[data-dialog-action="confirm"]')?.addEventListener('click', () => finish(true));

    document.body.appendChild(modal);
    window.addEventListener('keydown', onKeyDown, true);
    requestAnimationFrame(() => {
      modal.querySelector('[data-dialog-action="confirm"]')?.focus();
    });
  });
}

function armConfirmButton(btn, options = {}) {
  if (!btn || btn.dataset.confirmed) return false;

  const defaultLabel = options.defaultLabel ?? btn.textContent ?? '✕';
  const confirmLabel = options.confirmLabel ?? '❌';
  const defaultTitle = options.defaultTitle ?? btn.title ?? '';
  const confirmTitle = options.confirmTitle ?? defaultTitle;
  const timeoutMs = Number(options.timeoutMs ?? 3000);

  btn.dataset.confirmed = '1';
  btn.textContent = confirmLabel;
  btn.title = confirmTitle;
  if (options.confirmOpacity != null) btn.style.opacity = String(options.confirmOpacity);

  window.setTimeout(() => {
    if (!btn.dataset.confirmed) return;
    btn.textContent = defaultLabel;
    delete btn.dataset.confirmed;
    btn.title = defaultTitle;
  }, Number.isFinite(timeoutMs) ? timeoutMs : 3000);

  return true;
}

// ═══════════════════════════════════════════════════
//  Sidebar tabs
// ═══════════════════════════════════════════════════
function switchTab(tab, btn) {
  document.querySelectorAll('.sidebar-tabs button').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
  const activeBtn = btn || document.querySelector(`.sidebar-tabs button[data-tab="${tab}"]`);
  if (activeBtn) activeBtn.classList.add('active');
  const paneId = typeof getUiTabPaneMap === 'function' ? getUiTabPaneMap()?.[tab] : null;
  const pane = paneId ? document.getElementById(paneId) : null;
  if (pane) pane.classList.add('active');

  if (tab === 'resourcegraph' && typeof workspaceMgr !== 'undefined' && workspaceMgr.open) {
    workspaceMgr.open('resource-graph');
  }

  if (typeof executeUiLoadAction === 'function') {
    executeUiLoadAction(tab);
  }

  try {
    const cfg = typeof getUiTabConfig === 'function' ? getUiTabConfig(tab) : null;
    const route = cfg?.route || '';
    if (route && window.location.pathname !== route && window.history) {
      window.history.pushState({}, '', route);
    } else if (!route && window.location.pathname.startsWith('/debug/') && window.history) {
      window.history.pushState({}, '', '/');
    }
  } catch (_e) {}
}

function toggleSidebar() {
  const sb = document.getElementById('sidebar');
  sb.classList.toggle('collapsed');
  if (typeof applySidebarToggleState === 'function') applySidebarToggleState();
}

function toggleMobileSidebar() {
  const sb = document.getElementById('sidebar');
  if (!sb) return;
  sb.classList.toggle('collapsed');
  if (typeof applyMobileSidebarState === 'function') applyMobileSidebarState();
}

// Explicit window exposure — some loading paths (deferred / module wrappers) hide
// top-level function declarations from window, breaking manifest action lookups.
window.toggleMobileSidebar = toggleMobileSidebar;
window.toggleSidebar = toggleSidebar;

// ═══════════════════════════════════════════════════
//  Message rendering
// ═══════════════════════════════════════════════════
function toggleAction(uid) {
  const arrow = document.getElementById(uid + '_arrow');
  const body = document.getElementById(uid + '_body');
  if (arrow && body) { arrow.classList.toggle('open'); body.classList.toggle('open'); }
}

function scrollDown() {
  if (!autoScrollEnabled) return;
  const m = document.getElementById('messages');
  requestAnimationFrame(() => m.scrollTop = m.scrollHeight);
}

function scrollToBottomClick() {
  autoScrollEnabled = true;
  const m = document.getElementById('messages');
  m.scrollTop = m.scrollHeight;
  document.getElementById('scrollToBottom').classList.remove('visible');
}

// ═══════════════════════════════════════════════════
//  Markdown renderer
// ═══════════════════════════════════════════════════
function renderMarkdown(text) {
  if (!text) return '';
  const copyLabel = _markdownUiText('copy_label', 'copy');
  let html = text;
  html = html.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const ll = lang ? `<span class="lang-label">${lang}</span>` : '';
    return `<pre>${ll}<button class="copy-btn" onclick="copyCode(this)">${esc(copyLabel)}</button><code>${esc(code.trimEnd())}</code></pre>`;
  });
  html = html.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  html = html.replace(/^\|(.+)\|\n\|[-| :]+\|\n((?:\|.+\|\n?)*)/gm, (_, header, body) => {
    const ths = header.split('|').filter(Boolean).map(h => `<th>${h.trim()}</th>`).join('');
    const rows = body.trim().split('\n').map(r => {
      const tds = r.split('|').filter(Boolean).map(c => `<td>${c.trim()}</td>`).join('');
      return `<tr>${tds}</tr>`;
    }).join('');
    return `<table><thead><tr>${ths}</tr></thead><tbody>${rows}</tbody></table>`;
  });
  html = html.replace(/^#### (.+)$/gm, '<h4>$1</h4>');
  html = html.replace(/^### (.+)$/gm, '<h3>$1</h3>');
  html = html.replace(/^## (.+)$/gm, '<h2>$1</h2>');
  html = html.replace(/^# (.+)$/gm, '<h1>$1</h1>');
  html = html.replace(/^> (.+)$/gm, '<blockquote>$1</blockquote>');
  html = html.replace(/^---+$/gm, '<hr>');
  html = html.replace(/^[\-\*] (.+)$/gm, '<li>$1</li>');
  html = html.replace(/(<li>.*<\/li>\n?)+/g, '<ul>$&</ul>');
  html = html.replace(/^\d+\. (.+)$/gm, '<li>$1</li>');
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');
  html = html.replace(/~~(.+?)~~/g, '<del>$1</del>');
  html = html.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank">$1</a>');
  html = html.replace(/\n\n/g, '</p><p>');
  html = html.replace(/\n/g, '<br>');
  if (!html.startsWith('<')) html = '<p>' + html + '</p>';
  html = html.replace(/<p>\s*<\/p>/g, '');
  return html;
}
