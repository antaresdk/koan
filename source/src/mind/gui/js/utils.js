// ═══════════════════════════════════════════════════
//  Utilities & helpers
// ═══════════════════════════════════════════════════

function esc(str) {
  return str.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
// Keep old name for compatibility
const escapeHtml = esc;

function _personUiText(path, fallback) {
  const cfg = typeof getUiManagersConfig === 'function' ? getUiManagersConfig() : {};
  const value = path.split('.').reduce((current, key) => (
    current && typeof current === 'object' && Object.hasOwn(current, key) ? current[key] : undefined
  ), cfg?.entity?.person);
  if (value && typeof value === 'object' && (value.ru || value.en)) {
    return typeof _uiLabel === 'function'
      ? _uiLabel({title_i18n: value, title: fallback}) : (value.ru || value.en || fallback);
  }
  return typeof value === 'string' && value ? value : fallback;
}

function _personScore(value) {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(2) : '';
}

function _personText(value) {
  return typeof value === 'string' ? value : '';
}

function _personTimestamp(value) {
  if (typeof value !== 'string') return null;
  const parts = /^(\d{4})-(\d{2})-(\d{2})T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$/.exec(value);
  if (!parts) return null;
  const [year, month, day] = parts.slice(1).map(Number);
  const calendar = new Date(0);
  calendar.setUTCFullYear(year, month - 1, day);
  if (calendar.getUTCFullYear() !== year || calendar.getUTCMonth() !== month - 1 || calendar.getUTCDate() !== day) return null;
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return null;
  const locale = typeof getActiveUiLocale === 'function' ? getActiveUiLocale() : 'ru';
  const format = options => {
    try { return new Intl.DateTimeFormat(locale, options).format(date); }
    catch (_) { return new Intl.DateTimeFormat('ru', options).format(date); }
  };
  return {
    short: format({day:'numeric', month:'short'}).replace(/\.$/, ''),
    full: format({day:'numeric', month:'long', year:'numeric', hour:'2-digit', minute:'2-digit', timeZoneName:'short'}),
    iso: date.toISOString(),
  };
}

function _personRecords(value) {
  return Array.isArray(value) ? value.filter(item => item && typeof item === 'object' && !Array.isArray(item)) : [];
}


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
function handleKey(e) {
  if (e.isComposing) return;
  if (e.key === 'Escape' && streaming) {
    e.preventDefault();
    stopStreaming();
  } else if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    send(true);
  }
}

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
  if (existing) existing.dispatchEvent(new Event('app-confirm-dismiss'));

  const title = options.title || _dialogUiText('confirm_title', 'Подтвердите действие');
  const confirmLabel = options.confirmLabel || _dialogUiText('confirm_label', 'Продолжить');
  const cancelLabel = options.cancelLabel || _dialogUiText('cancel_label', 'Отмена');
  const modal = document.createElement('div');
  const titleId = `appConfirmTitle_${Date.now()}`;
  modal.className = 'mgr-modal app-confirm-modal';
  modal.innerHTML = `<div class="modal-body" role="dialog" aria-modal="true" aria-labelledby="${titleId}">
    <h3 id="${titleId}">${esc(String(title))}</h3>
    <div class="modal-hint">${_dialogMessageHtml(message)}</div>
    <div class="modal-actions">
      <button class="btn" type="button" data-dialog-action="cancel">${esc(String(cancelLabel))}</button>
      <button class="btn btn-primary" type="button" data-dialog-action="confirm">${esc(String(confirmLabel))}</button>
    </div>
  </div>`;

  return new Promise(resolve => {
    const previousActive = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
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
        event.stopPropagation();
        finish(false);
      } else if (event.key === 'Tab') {
        const buttons = Array.from(modal.querySelectorAll('button:not(:disabled)'));
        const first = buttons[0];
        const last = buttons[buttons.length - 1];
        if (!modal.contains(document.activeElement) ||
            (event.shiftKey && document.activeElement === first) ||
            (!event.shiftKey && document.activeElement === last)) {
          event.preventDefault();
          (event.shiftKey ? last : first)?.focus();
        }
      }
    };

    modal.addEventListener('app-confirm-dismiss', () => finish(false), {once: true});
    modal.addEventListener('click', (event) => {
      if (event.target === modal) finish(false);
    });
    modal.querySelector('[data-dialog-action="cancel"]')?.addEventListener('click', () => finish(false));
    modal.querySelector('[data-dialog-action="confirm"]')?.addEventListener('click', () => finish(true));

    document.body.appendChild(modal);
    window.addEventListener('keydown', onKeyDown, true);
    requestAnimationFrame(() => {
      if (!settled) modal.querySelector('[data-dialog-action="cancel"]')?.focus();
    });
  });
}

// Explicitly initialized menus only; legacy popup classes retain their own lifecycle.
function setupAppMenu(menu, {trigger = null, onClose = null} = {}) {
  if (!menu?.matches('.menu')) throw new TypeError('Expected a .menu element');
  let opened = false;
  const items = () => Array.from(menu.querySelectorAll('button.menu-item'))
    .filter(item => item.closest('.menu') === menu && !item.disabled &&
      item.getAttribute('aria-disabled') !== 'true' && !item.hidden && item.getClientRects().length);
  const close = ({restoreFocus = true} = {}) => {
    if (!opened) return;
    opened = false;
    menu.hidden = true;
    trigger?.setAttribute('aria-expanded', 'false');
    if (restoreFocus && trigger?.isConnected) trigger.focus();
    if (typeof onClose === 'function') onClose();
  };
  const keydown = event => {
    if (!opened) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === 'Tab') {
      // Restore the trigger before native Tab navigation so focus can leave the menu.
      close();
    } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      const enabled = items();
      if (!enabled.length) return;
      event.preventDefault();
      const index = enabled.indexOf(document.activeElement);
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? enabled.length - 1 :
        (index + (event.key === 'ArrowDown' ? 1 : -1) + enabled.length) % enabled.length;
      enabled[next].focus();
    }
  };
  const click = event => {
    const item = event.target.closest('button.menu-item');
    if (!item || item.closest('.menu') !== menu) return;
    if (item.disabled || item.getAttribute('aria-disabled') === 'true') {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    close();
  };
  menu.addEventListener('keydown', keydown);
  menu.addEventListener('click', click, true);
  menu.hidden = true;
  trigger?.setAttribute('aria-expanded', 'false');
  return {
    open() {
      opened = true;
      menu.hidden = false;
      trigger?.setAttribute('aria-expanded', 'true');
      items()[0]?.focus();
    },
    close,
    destroy() {
      close();
      menu.removeEventListener('keydown', keydown);
      menu.removeEventListener('click', click, true);
    },
  };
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
const _loadedCentralTabs = new Set();
function switchTab(tab, btn) {
  const activeBtn = btn || document.querySelector(`.sidebar-tabs button[data-tab="${tab}"]`);
  const wasSelected = activeBtn?.classList.contains('active');
  document.querySelectorAll('.sidebar-tabs button').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
  if (activeBtn) activeBtn.classList.add('active');
  const paneId = typeof getUiTabPaneMap === 'function' ? getUiTabPaneMap()?.[tab] : null;
  const pane = paneId ? document.getElementById(paneId) : null;
  if (pane?.classList.contains('tab-pane')) pane.classList.add('active');

  const central = typeof workspaceMgr !== 'undefined' ? workspaceMgr.forSidebarTab(tab) : null;
  if (central) {
    workspaceMgr.open(central);
    if (btn && central !== 'channels' && window.innerWidth <= 768) {
      document.getElementById('sidebar')?.classList.add('collapsed');
      if (typeof applyMobileSidebarState === 'function') applyMobileSidebarState();
    }
  } else if (typeof workspaceMgr !== 'undefined') {
    workspaceMgr.resumeConversation();
  }

  // Central forms stay mounted, including unsaved fields. Native refresh controls
  // still call their manager directly. The graph owns its load in workspaceMgr.
  const persistentPage = central && central !== 'channels' && central !== 'resource-graph';
  const shouldLoad = persistentPage ? !_loadedCentralTabs.has(tab) : !wasSelected;
  if (central !== 'resource-graph' && shouldLoad && typeof executeUiLoadAction === 'function') {
    executeUiLoadAction(tab);
    if (persistentPage) _loadedCentralTabs.add(tab);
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
function _markdownHref(value) {
  // Undo only our own escaping, once. HTML entities from the author stay literal.
  const raw = value.replace(/&quot;/g, '"').replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>').replace(/&amp;/g, '&').trim();
  if (!raw || /[\u0000-\u0020\u007f-\u009f]/.test(raw)) return null;
  try {
    const url = new URL(raw, document.baseURI);
    return ['http:', 'https:', 'mailto:'].includes(url.protocol) ? url.href : null;
  } catch (_) {
    return null;
  }
}

function _markdownEmphasis(html) {
  return html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g, '<em>$1</em>').replace(/~~(.+?)~~/g, '<del>$1</del>');
}

function renderMarkdown(text) {
  if (!text) return '';
  const copyLabel = _markdownUiText('copy_label', 'copy');
  const source = String(text).replace(/\r\n?/g, '\n');
  // Source HTML is text. Protect generated code/links from later Markdown passes.
  // Choose a marker absent from the source, so authors cannot forge a fragment.
  let marker = '\u0000md';
  while (source.includes(marker)) marker += 'x';
  const fragments = [];
  const protect = html => `${marker}${fragments.push(html) - 1}\u0000`;
  let html = esc(source);
  html = html.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const ll = lang ? `<span class="lang-label">${lang}</span>` : '';
    return protect(`<pre>${ll}<button class="copy-btn" onclick="copyCode(this)">${esc(copyLabel)}</button><code>${code.trimEnd()}</code></pre>`);
  });
  html = html.replace(/(?<!\\)`([^`\n]+)(?<!\\)`/g, (_, code) => protect(`<code>${code}</code>`));
  // Code keeps its backslashes. Escaped punctuation outside code stays literal.
  html = html.replace(/\\([\\`*_\[\]{}()#+.!|~-])/g, (_, char) => protect(char));
  html = html.replace(/\[([^\]\n]+)\]\(([^)\n]+)\)/g, (_, label, target) => {
    const href = target.includes(marker) ? null : _markdownHref(target);
    const caption = _markdownEmphasis(label);
    return protect(href === null ? caption :
      `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${caption}</a>`);
  });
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
  html = html.replace(/^&gt; (.+)$/gm, '<blockquote>$1</blockquote>');
  html = html.replace(/^---+$/gm, '<hr>');
  html = html.replace(/^[\-\*] (.+)$/gm, '<li>$1</li>');
  html = html.replace(/(<li>.*<\/li>\n?)+/g, '<ul>$&</ul>');
  html = html.replace(/^\d+\. (.+)$/gm, '<li>$1</li>');
  html = _markdownEmphasis(html);
  html = html.replace(/\n\n/g, '</p><p>');
  html = html.replace(/\n/g, '<br>');
  if (!html.startsWith('<')) html = '<p>' + html + '</p>';
  html = html.replace(/<p>\s*<\/p>/g, '');
  const fragmentPattern = new RegExp(`${marker}(\\d+)\u0000`, 'g');
  const restore = (_, index) => fragments[Number(index)].replace(fragmentPattern, restore);
  return html.replace(fragmentPattern, restore);
}

// Native buttons and checkboxes supply Space/Enter activation. Only state belongs here.
function sharedControlBlocked(control) {
  return control.disabled || control.getAttribute('aria-disabled') === 'true' ||
    control.getAttribute('aria-busy') === 'true' || control.classList.contains('toggle-locked');
}
document.addEventListener('click', event => {
  const control = event.target.closest('.btn, .toggle, .segmented-item');
  if (!control) return;
  if (sharedControlBlocked(control)) {
    event.preventDefault();
    event.stopImmediatePropagation();
    return;
  }
  if (control.matches('button.toggle[role="switch"]')) {
    control.setAttribute('aria-checked', String(control.getAttribute('aria-checked') !== 'true'));
    control.dispatchEvent(new Event('change', {bubbles: true}));
  }
  if (control.matches('button.segmented-item')) {
    const group = control.closest('.segmented');
    if (!group) return;
    const isTab = control.getAttribute('role') === 'tab';
    group.querySelectorAll('.segmented-item').forEach(item => {
      if (item.closest('.segmented') !== group) return;
      item.setAttribute(isTab ? 'aria-selected' : 'aria-pressed', String(item === control));
      if (isTab) {
        item.tabIndex = item === control ? 0 : -1;
        const panel = document.getElementById(item.getAttribute('aria-controls'));
        if (panel && panel.getAttribute('role') === 'tabpanel') panel.hidden = item !== control;
      }
    });
    control.dispatchEvent(new Event('change', {bubbles: true}));
  }
}, true);
document.addEventListener('keydown', event => {
  const current = event.target.closest('.segmented-item[role="tab"]');
  if (!current || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  const group = current.closest('.segmented');
  if (!group || sharedControlBlocked(current)) return;
  const items = Array.from(group.querySelectorAll('.segmented-item[role="tab"]'))
    .filter(item => item.closest('.segmented') === group && !sharedControlBlocked(item));
  if (!items.length) return;
  event.preventDefault();
  const index = items.indexOf(current);
  const target = event.key === 'Home' ? items[0] : event.key === 'End' ? items[items.length - 1] :
    items[(index + (event.key === 'ArrowRight' ? 1 : -1) + items.length) % items.length];
  target.focus();
  target.click();
});
