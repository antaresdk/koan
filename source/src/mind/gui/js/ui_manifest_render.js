// ═══════════════════════════════════════════════════
//  UI Manifest render helpers
// ═══════════════════════════════════════════════════

const _UI_GROUP_LABELS = {
  communication: { en: 'Communication', ru: 'Общение' },
  system: { en: 'System', ru: 'Система' },
};

function getActiveUiLocale(manifest) {
  const source = manifest || (typeof uiManifest !== 'undefined' ? uiManifest : null);
  const lang = (source && source.language) || 'ru';
  return String(lang || 'ru').toLowerCase().split('-')[0];
}

function _uiLabel(obj, manifest) {
  if (!obj) return '';
  const locale = getActiveUiLocale(manifest);
  const i18n = obj.title_i18n;
  if (i18n && typeof i18n === 'object') {
    if (i18n[locale]) return i18n[locale];
    if (i18n.ru) return i18n.ru;
    if (i18n.en) return i18n.en;
  }
  return obj.title || '';
}

function _uiGroupLabel(group, manifest) {
  const labels = _UI_GROUP_LABELS[group];
  if (!labels) return group || '';
  const locale = getActiveUiLocale(manifest);
  return labels[locale] || labels.ru || labels.en || group;
}

function _tabIconSvg(icon) {
  const icons = {
    stacks: '<svg viewBox="0 0 20 20" width="18" height="18"><rect x="3" y="3" width="14" height="4" rx="1" fill="currentColor" opacity=".9"/><rect x="3" y="9" width="14" height="4" rx="1" fill="currentColor" opacity=".6"/><rect x="3" y="15" width="14" height="2" rx="1" fill="currentColor" opacity=".3"/></svg>',
    inbox: '<svg viewBox="0 0 20 20" width="18" height="18"><path d="M3 5.5A2.5 2.5 0 0 1 5.5 3h9A2.5 2.5 0 0 1 17 5.5V15a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5.5z" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M4 11h3l1.5 2h3L13 11h3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M6.5 6.5h7" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" opacity=".55"/></svg>',
    userrequests: '<svg viewBox="0 0 20 20" width="18" height="18"><circle cx="10" cy="7" r="4" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M10 12.5c-4 0-7 2-7 4v1h14v-1c0-2-3-4-7-4z" fill="currentColor" opacity=".7"/></svg>',
    persons: '<svg viewBox="0 0 20 20" width="18" height="18"><circle cx="7" cy="7" r="3" fill="none" stroke="currentColor" stroke-width="1.5"/><circle cx="13.5" cy="7.5" r="2.5" fill="none" stroke="currentColor" stroke-width="1.3" opacity=".85"/><path d="M3.5 17c0-2.2 1.6-3.5 3.5-3.5S10.5 14.8 10.5 17M11.5 17c0-1.8 1.3-3 2.5-3s2.5 1.2 2.5 3" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/></svg>',
    kernel: '<svg viewBox="0 0 20 20" width="18" height="18"><rect x="4" y="4" width="12" height="12" rx="2" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M8 1.5v3M12 1.5v3M8 15.5v3M12 15.5v3M1.5 8h3M1.5 12h3M15.5 8h3M15.5 12h3" stroke="currentColor" stroke-width="1.2" stroke-linecap="round"/><circle cx="10" cy="10" r="2.3" fill="currentColor" opacity=".75"/></svg>',
    entities: '<svg viewBox="0 0 20 20" width="18" height="18"><rect x="3" y="2" width="14" height="16" rx="2" fill="none" stroke="currentColor" stroke-width="1.5"/><line x1="6" y1="6" x2="14" y2="6" stroke="currentColor" stroke-width="1.5"/><line x1="6" y1="10" x2="14" y2="10" stroke="currentColor" stroke-width="1.2" opacity=".6"/><line x1="6" y1="14" x2="11" y2="14" stroke="currentColor" stroke-width="1.2" opacity=".4"/></svg>',
    insights: '<svg viewBox="0 0 20 20" width="18" height="18"><path d="M10 2a5 5 0 0 1 3 9v2a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1v-2A5 5 0 0 1 10 2z" fill="currentColor" opacity=".8"/><rect x="8" y="15" width="4" height="2" rx="1" fill="currentColor" opacity=".5"/></svg>',
    modules: '<svg viewBox="0 0 20 20" width="18" height="18"><rect x="2" y="2" width="7" height="7" rx="1.5" fill="currentColor" opacity=".8"/><rect x="11" y="2" width="7" height="7" rx="1.5" fill="currentColor" opacity=".6"/><rect x="2" y="11" width="7" height="7" rx="1.5" fill="currentColor" opacity=".6"/><rect x="11" y="11" width="7" height="7" rx="1.5" fill="currentColor" opacity=".4"/></svg>',
    settings: '<svg viewBox="0 0 20 20" width="18" height="18"><circle cx="10" cy="10" r="3" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M10 1v3M10 16v3M1 10h3M16 10h3M3.5 3.5l2 2M14.5 14.5l2 2M3.5 16.5l2-2M14.5 5.5l2-2" stroke="currentColor" stroke-width="1.2" stroke-linecap="round"/></svg>',
    channels: '<svg viewBox="0 0 20 20" width="18" height="18"><path d="M3 5h14v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5z" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M7 5V3h6v2" fill="none" stroke="currentColor" stroke-width="1.2"/><circle cx="10" cy="10" r="1.5" fill="currentColor" opacity=".7"/></svg>',
    connections: '<svg viewBox="0 0 20 20" width="18" height="18"><path d="M6.5 7.5h-1A3.5 3.5 0 0 0 2 11v0a3.5 3.5 0 0 0 3.5 3.5h3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><path d="M13.5 12.5h1A3.5 3.5 0 0 0 18 9v0a3.5 3.5 0 0 0-3.5-3.5h-3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/><path d="M7.5 10h5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
    satellites: '<svg viewBox="0 0 20 20" width="18" height="18"><circle cx="10" cy="10" r="2.5" fill="currentColor" opacity=".9"/><path d="M10 4a6 6 0 0 1 6 6" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" opacity=".7"/><path d="M10 1a9 9 0 0 1 9 9" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" opacity=".4"/><path d="M10 16a6 6 0 0 1-6-6" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" opacity=".7"/><path d="M10 19a9 9 0 0 1-9-9" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" opacity=".4"/></svg>',
    info: '<svg viewBox="0 0 20 20" width="18" height="18"><rect x="2" y="11" width="3" height="7" rx="1" fill="currentColor" opacity=".5"/><rect x="7" y="7" width="3" height="11" rx="1" fill="currentColor" opacity=".7"/><rect x="12" y="3" width="3" height="15" rx="1" fill="currentColor" opacity=".85"/><rect x="17" y="9" width="2" height="9" rx="1" fill="currentColor" opacity=".4"/></svg>',
  };
  return icons[icon] || '<span>' + (icon || '?') + '</span>';
}

function _controlIconSvg(icon) {
  const icons = {
    refresh: '<svg viewBox="0 0 20 20" width="14" height="14"><path d="M17 10a7 7 0 1 1-2-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><path d="M17 3v5h-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    sliders: '<svg viewBox="0 0 20 20" width="14" height="14"><path d="M10 2v16M4 6h4M12 6h4M2 14h6M12 14h6" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>',
    plus: '<svg viewBox="0 0 20 20" width="14" height="14"><path d="M10 4v12M4 10h12" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
    menu: '<svg viewBox="0 0 20 20" width="20" height="20"><path d="M3 5h14M3 10h14M3 15h14" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
    close: '<svg viewBox="0 0 20 20" width="16" height="16"><path d="M5 5l10 10M15 5L5 15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
    chevron_left: '<svg viewBox="0 0 20 20" width="14" height="14"><path d="M12 4l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
    chevron_right: '<svg viewBox="0 0 20 20" width="14" height="14"><path d="M8 4l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>',
    send: '<svg viewBox="0 0 20 20" width="18" height="18"><path d="M17 10L3 3l4 7-4 7z" fill="currentColor"/></svg>',
    scroll_down: '<svg viewBox="0 0 20 20" width="14" height="14"><path d="M10 14l-5-5h10z" fill="currentColor"/></svg>',
  };
  return icons[icon] || '';
}

function _renderSidebarTabsFromManifest(manifest) {
  const root = document.getElementById('sidebarTabs');
  if (!root) return;

  const tabs = Array.isArray(manifest?.tabs) ? manifest.tabs : [];
  if (!tabs.length) {
    _uiTabPaneMap = { ..._defaultTabPaneMap };
    _uiTabConfigMap = { ..._fallbackUiTabState.configMap };
    return;
  }

  const { paneMap: nextMap, configMap: nextConfigMap } = _buildUiTabState(manifest);
  root.innerHTML = '';

  let lastGroup = null;
  for (const tab of tabs) {
    if (tab.visible === false) continue;
    if (!tab.id || !tab.pane_id) continue;

    const group = tab.group || 'communication';
    if (group !== lastGroup) {
      const heading = document.createElement('div');
      heading.className = 'sidebar-group-label';
      heading.textContent = _uiGroupLabel(group, manifest);
      heading.setAttribute('role', 'heading');
      heading.setAttribute('aria-level', '2');
      root.appendChild(heading);
    }
    lastGroup = group;

    const btn = document.createElement('button');
    btn.dataset.tab = tab.id;
    if (tab.button_id) btn.id = tab.button_id;
    const label = _uiLabel(tab, manifest);
    btn.title = label || tab.id;
    btn.setAttribute('aria-label', label || tab.id);
    const icon = document.createElement('span');
    icon.className = 'sidebar-nav-icon';
    icon.setAttribute('aria-hidden', 'true');
    icon.innerHTML = _tabIconSvg(tab.icon);
    const caption = document.createElement('span');
    caption.className = 'sidebar-nav-label';
    caption.textContent = label || tab.id;
    btn.appendChild(icon);
    btn.appendChild(caption);
    btn.onclick = () => switchTab(tab.id, btn);
    root.appendChild(btn);
  }

  _uiTabPaneMap = Object.keys(nextMap).length ? nextMap : { ..._defaultTabPaneMap };
  _uiTabConfigMap = Object.keys(nextConfigMap).length ? nextConfigMap : { ..._fallbackUiTabState.configMap };

  for (const paneId of Object.values(nextMap)) {
    renderPaneFromManifest(paneId);
  }

  const visibleTabs = tabs.filter((t) => t && t.visible !== false && t.id && t.pane_id);
  const route = typeof getUiDebugRoute === 'function' ? getUiDebugRoute() : null;
  const routeTab = route && visibleTabs.find((t) => t.id === route.tab_id);
  const defaultTab = routeTab || visibleTabs.find((t) => t.default) || visibleTabs[0];
  if (!defaultTab) return;
  const defaultBtn = root.querySelector('button[data-tab="' + defaultTab.id + '"]');
  if (defaultBtn) switchTab(defaultTab.id, defaultBtn);
}

function activateUiRouteFromLocation() {
  const route = typeof getUiDebugRoute === 'function' ? getUiDebugRoute() : null;
  if (!route || typeof isUiDeveloperToolsEnabled !== 'function' || !isUiDeveloperToolsEnabled()) return false;
  const btn = document.querySelector('.sidebar-tabs button[data-tab="' + route.tab_id + '"]');
  if (!btn) return false;
  switchTab(route.tab_id, btn);
  return true;
}

function _resolveUiCallable(path) {
  if (!path || typeof path !== 'string') return null;
  const parts = path.split('.');
  let ctx = window;
  let owner = null;
  for (const part of parts) {
    if (!ctx || !(part in ctx)) return null;
    owner = ctx;
    ctx = ctx[part];
  }
  return typeof ctx === 'function' ? ctx.bind(owner || window) : null;
}

function _renderPaneToolbar(paneEl, toolbarCfg) {
  const titleEl = paneEl.querySelector('.mgr-toolbar .toolbar-label');
  if (titleEl && toolbarCfg) {
    const label = _uiLabel(toolbarCfg, typeof uiManifest !== 'undefined' ? uiManifest : null);
    if (label) titleEl.textContent = label;
  }

  const controlsHost = toolbarCfg?.controls_target_id
    ? document.getElementById(toolbarCfg.controls_target_id)
    : null;
  if (!controlsHost) return;

  _renderControlsHost(controlsHost, toolbarCfg.controls);
}

function _buttonInnerHtml(control) {
  const iconHtml = control.icon ? _controlIconSvg(control.icon) : '';
  if (control.label) {
    return iconHtml ? iconHtml + '<span>' + control.label + '</span>' : control.label;
  }
  return iconHtml;
}

function _applyButtonControl(button, control) {
  if (!button || !control) return;
  if (control.id) button.id = control.id;
  button.type = 'button';
  button.className = control.class || 'btn icon-btn';
  button.title = control.title || '';
  button.innerHTML = _buttonInnerHtml(control);
  button.style.display = control.visible === false ? 'none' : '';
  button.onclick = () => {
    const action = _resolveUiCallable(control.action);
    if (action) action();
  };
}

function _renderControlsHost(controlsHost, controls) {
  if (!controlsHost) return;

  controlsHost.innerHTML = '';
  const nextControls = Array.isArray(controls) ? controls : [];
  for (const control of nextControls) {
    if (control.type === 'button') {
      const button = document.createElement('button');
      _applyButtonControl(button, control);
      controlsHost.appendChild(button);
      continue;
    }

    if (control.type === 'input') {
      const input = document.createElement('input');
      if (control.id) input.id = control.id;
      input.type = control.input_type || 'text';
      input.className = control.class || '';
      input.placeholder = control.placeholder || '';
      const onInput = _resolveUiCallable(control.on_input_action);
      if (onInput) {
        input.oninput = () => onInput(input.value);
      }
      controlsHost.appendChild(input);
      continue;
    }

    if (control.type === 'dynamic_select') {
      const select = document.createElement('select');
      if (control.id) select.id = control.id;
      if (control.class) select.className = control.class;
      if (control.placeholder) {
        const ph = document.createElement('option');
        ph.value = '';
        ph.textContent = control.placeholder;
        select.appendChild(ph);
      }
      const onChange = _resolveUiCallable(control.on_change_action);
      if (onChange) {
        select.onchange = () => onChange(select.value);
      }
      controlsHost.appendChild(select);
      continue;
    }

    if (control.type === 'sort_group') {
      const sortGroup = document.createElement('div');
      sortGroup.className = control.class || 'entity-sort-group';
      const sortAction = _resolveUiCallable(control.action);
      const buttons = Array.isArray(control.buttons) ? control.buttons : [];
      for (const sortBtnCfg of buttons) {
        const sortBtn = document.createElement('button');
        sortBtn.className = control.button_class || 'entity-sort-btn';
        if (sortBtnCfg.active) sortBtn.classList.add('active');
        sortBtn.dataset.sort = String(sortBtnCfg.field || '');
        sortBtn.dataset.order = String(sortBtnCfg.order || '');
        sortBtn.title = sortBtnCfg.title || '';
        sortBtn.textContent = String(sortBtnCfg.label || sortBtnCfg.field || '');
        sortBtn.onclick = () => {
          if (sortAction && sortBtnCfg.field) sortAction(sortBtnCfg.field);
        };
        sortGroup.appendChild(sortBtn);
      }
      controlsHost.appendChild(sortGroup);
    }
  }
}

function _renderPaneFilter(paneCfg) {
  const filterCfg = paneCfg?.filter;
  if (!filterCfg) return;
  const select = filterCfg.target_id ? document.getElementById(filterCfg.target_id) : null;
  if (!select) return;

  const current = select.value;
  const options = Array.isArray(filterCfg.options) ? filterCfg.options : [];
  select.innerHTML = '';
  for (const opt of options) {
    const el = document.createElement('option');
    el.value = String(opt.value ?? '');
    el.textContent = String(opt.label ?? opt.value ?? '');
    select.appendChild(el);
  }

  const values = options.map((o) => String(o.value ?? ''));
  if (values.includes(current)) {
    select.value = current;
  } else {
    select.value = String(filterCfg.default ?? '');
  }

  const action = _resolveUiCallable(filterCfg.on_change_action);
  if (action) {
    select.onchange = () => action();
  }
}

function _renderInfoSectionsOrder(paneCfg, paneEl) {
  const sections = Array.isArray(paneCfg?.sections) ? paneCfg.sections : [];
  if (!sections.length) return;

  for (const section of sections) {
    const targetId = section?.target_id;
    if (!targetId) continue;
    const node = document.getElementById(targetId);
    if (!node) continue;
    node.style.display = section.visible === false ? 'none' : '';
    paneEl.appendChild(node);
  }
}

function _renderStatusIndicator(cfg) {
  const host = cfg?.target_id ? document.getElementById(cfg.target_id) : null;
  if (!host) return;

  if (cfg.id) document.getElementById(cfg.id)?.remove();
  const indicator = document.createElement('div');
  if (cfg.id) indicator.id = cfg.id;
  indicator.className = cfg.class || 'status-indicator';
  indicator.title = cfg.title || '';

  const dot = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  dot.setAttribute('class', 'status-icon');
  dot.setAttribute('viewBox', '0 0 12 12');
  dot.setAttribute('aria-hidden', 'true');
  indicator.appendChild(dot);

  const label = document.createElement('span');
  if (cfg.label_id) label.id = cfg.label_id;
  label.className = cfg.label_class || 'status-label';
  label.textContent = cfg.label || '';
  indicator.appendChild(label);

  host.prepend(indicator);
  indicator.setAttribute('role', 'status');
  indicator.setAttribute('aria-live', 'polite');
  if (typeof syncHeaderStatus === 'function') syncHeaderStatus();
}

function _applyChromeButtonConfig(cfg) {
  const button = cfg?.target_id ? document.getElementById(cfg.target_id) : null;
  if (!button) return;
  _applyButtonControl(button, cfg);
}

function applySidebarToggleState() {
  const cfg = getUiChromeConfig('sidebar_toggle') || null;
  const button = cfg?.target_id ? document.getElementById(cfg.target_id) : null;
  const sidebar = document.getElementById('sidebar');
  if (!cfg || !button || !sidebar) return;

  const collapsed = sidebar.classList.contains('collapsed');
  _applyButtonControl(button, {
    ...cfg,
    icon: collapsed
      ? (cfg.collapsed_icon || 'chevron_right')
      : (cfg.expanded_icon || cfg.icon || 'chevron_left'),
  });
}

function applyMobileSidebarState() {
  const sidebar = document.getElementById('sidebar');
  if (!sidebar) return;

  const collapsed = sidebar.classList.contains('collapsed');
  const menuCfg = getUiChromeConfig('mobile_menu_button') || null;
  const overlayCfg = getUiChromeConfig('sidebar_overlay') || null;
  const menuButton = menuCfg?.target_id ? document.getElementById(menuCfg.target_id) : null;
  const overlay = overlayCfg?.target_id ? document.getElementById(overlayCfg.target_id) : null;

  if (menuCfg && menuButton) {
    _applyButtonControl(menuButton, {
      ...menuCfg,
      title: collapsed
        ? (menuCfg.collapsed_title || menuCfg.title || 'Открыть меню')
        : (menuCfg.expanded_title || menuCfg.title || 'Скрыть меню'),
      icon: collapsed
        ? (menuCfg.collapsed_icon || menuCfg.icon || 'menu')
        : (menuCfg.expanded_icon || menuCfg.icon || 'close'),
    });
  }

  if (overlayCfg && overlay) {
    overlay.className = collapsed
      ? (overlayCfg.collapsed_class || overlayCfg.class || 'sidebar-overlay')
      : (overlayCfg.expanded_class || overlayCfg.class || 'sidebar-overlay visible');
    overlay.style.display = overlayCfg.visible === false ? 'none' : '';
  }
}

function _applyChromeOverlayConfig(cfg) {
  const overlay = cfg?.target_id ? document.getElementById(cfg.target_id) : null;
  if (!overlay) return;
  overlay.className = cfg.class || 'sidebar-overlay';
  overlay.title = cfg.title || '';
  overlay.style.display = cfg.visible === false ? 'none' : '';
  overlay.onclick = () => {
    const action = _resolveUiCallable(cfg.action);
    if (action) action();
  };
}

function applyComposerSendButtonState(state = 'idle') {
  if (typeof channelsMgr !== 'undefined' && channelsMgr.activeChannelKey()) {
    channelsMgr.syncComposer();
    return;
  }
  const composer = getUiChromeConfig('composer') || {};
  const sendCfg = composer.send_button || null;
  const buttonId = sendCfg?.target_id || 'sendBtn';
  const button = document.getElementById(buttonId);
  if (!button) return;

  if (state === 'processing') {
    button.disabled = false;
    button.classList.add('processing');
    button.textContent = composer.send_button_processing_label || '⏹';
    button.title = composer.send_button_processing_title || 'Остановить генерацию';
    return;
  }

  button.disabled = false;
  button.classList.remove('processing');
  if (sendCfg) {
    _applyButtonControl(button, sendCfg);
    return;
  }
  button.textContent = '➤';
  button.title = '';
}

function renderChromeFromManifest(manifest) {
  const chrome = manifest?.chrome;
  if (!chrome || typeof chrome !== 'object') return;

  // На mobile/satellite сайдбар по умолчанию свёрнут — раскрытие через hamburger.
  const profile = manifest.profile || _currentUiProfile;
  if (profile === 'mobile' || profile === 'satellite') {
    const sb = document.getElementById('sidebar');
    if (sb && !sb.dataset.mobileInitDone) {
      sb.classList.add('collapsed');
      sb.dataset.mobileInitDone = '1';
    }
  }

  if (chrome.mobile_menu_button) {
    _applyChromeButtonConfig(chrome.mobile_menu_button);
    applyMobileSidebarState();
  }

  if (chrome.sidebar_toggle) {
    _applyChromeButtonConfig(chrome.sidebar_toggle);
    applySidebarToggleState();
  }

  if (chrome.sidebar_overlay) {
    _applyChromeOverlayConfig(chrome.sidebar_overlay);
    applyMobileSidebarState();
  }

  if (chrome.status_indicator) {
    _renderStatusIndicator(chrome.status_indicator);
  }
  const developerToggle = document.getElementById('headerDeveloperToggle');
  if (developerToggle) developerToggle.checked = manifest.developer_tools?.enabled === true;
  for (const [id, key] of [['headerDeveloperLabel', 'developer']]) {
    const node = document.getElementById(id);
    if (node) node.textContent = chrome.shell?.[key] || '';
  }
  const workspaceTabs = document.getElementById('workspaceTabs');
  if (workspaceTabs) workspaceTabs.setAttribute('aria-label', chrome.shell?.workspace_label || '');

  const scrollToBottom = chrome.scroll_to_bottom;
  if (scrollToBottom?.controls_target_id) {
    _renderControlsHost(
      document.getElementById(scrollToBottom.controls_target_id),
      scrollToBottom.controls,
    );
  }

  const feedSelection = chrome.feed_selection;
  if (feedSelection?.label_target_id) {
    const labelEl = document.getElementById(feedSelection.label_target_id);
    if (labelEl && feedSelection.label) {
      labelEl.textContent = feedSelection.label;
    }
  }
  if (feedSelection?.controls_target_id) {
    _renderControlsHost(
      document.getElementById(feedSelection.controls_target_id),
      feedSelection.controls,
    );
  }

  const composer = chrome.composer;
  if (composer?.controls_target_id) {
    _renderControlsHost(
      document.getElementById(composer.controls_target_id),
      composer.controls,
    );
  }
  const pastePopover = composer?.paste_popover;
  if (pastePopover?.hint_target_id) {
    const hintEl = document.getElementById(pastePopover.hint_target_id);
    if (hintEl && pastePopover.hint) {
      hintEl.textContent = pastePopover.hint;
    }
  }
  if (pastePopover?.input_target_id) {
    const popoverInputEl = document.getElementById(pastePopover.input_target_id);
    if (popoverInputEl && pastePopover.input_placeholder) {
      popoverInputEl.placeholder = pastePopover.input_placeholder;
    }
  }
  if (pastePopover?.cancel_button) {
    _applyChromeButtonConfig(pastePopover.cancel_button);
  }
  if (pastePopover?.confirm_button) {
    _applyChromeButtonConfig(pastePopover.confirm_button);
  }
  if (composer?.input_target_id) {
    const inputEl = document.getElementById(composer.input_target_id);
    if (inputEl) {
      const placeholder = _uiLabel(
        { title: composer.input_placeholder, title_i18n: composer.input_placeholder_i18n },
        typeof uiManifest !== 'undefined' ? uiManifest : null,
      );
      if (placeholder) inputEl.placeholder = placeholder;
    }
  }
  if (composer?.send_button) {
    _applyChromeButtonConfig(composer.send_button);
  }
  if (composer?.hint_target_id) {
    const hintEl = document.getElementById(composer.hint_target_id);
    if (hintEl && composer.hint) {
      hintEl.textContent = composer.hint;
    }
  }
  if (typeof channelsMgr !== 'undefined') channelsMgr.syncComposer();
}

function renderPaneFromManifest(paneId) {
  const paneCfg = getUiPaneConfig(paneId);
  if (!paneCfg) return;
  const paneEl = document.getElementById(paneId);
  if (!paneEl) return;

  if (paneCfg.header_toolbar) {
    _renderPaneToolbar(paneEl, paneCfg.header_toolbar);
  }

  if (paneCfg.toolbar) {
    _renderPaneToolbar(paneEl, paneCfg.toolbar);
  }

  if (paneCfg.filter) {
    _renderPaneFilter(paneCfg);
  }

  if (paneCfg.section_titles && typeof paneCfg.section_titles === 'object') {
    for (const [titleId, titleText] of Object.entries(paneCfg.section_titles)) {
      const titleEl = document.getElementById(titleId);
      if (!titleEl || !titleText) continue;
      const count = titleEl.querySelector('.count');
      if (count) {
        titleEl.innerHTML = '';
        titleEl.appendChild(document.createTextNode(titleText + ' '));
        titleEl.appendChild(count);
      } else {
        titleEl.textContent = titleText;
      }
    }
  }

  if (paneCfg.sections) {
    _renderInfoSectionsOrder(paneCfg, paneEl);
  }

  if (paneCfg.kind === 'stats') {
    _renderInfoStatsPanels();
  }
}

function executeUiLoadAction(tabId) {
  const cfg = getUiTabConfig(tabId);
  const actions = cfg?.load_action;
  if (!actions) return;

  const queue = Array.isArray(actions) ? actions : [actions];
  for (const actionPath of queue) {
    const callable = _resolveUiCallable(actionPath);
    if (callable) {
      try {
        callable();
      } catch (error) {
        console.warn('load_action failed for ' + tabId + ': ' + actionPath, error);
      }
    }
  }
}

function _renderInfoStatItems(panelId, items, placeholder) {
  const panel = document.getElementById(panelId);
  if (!panel || !Array.isArray(items) || !items.length) return;

  // Conditional status rows keep the last observed state when chrome is rebuilt.
  const retained = new Map();
  for (const item of items) {
    if (!item?.row_id) continue;
    const row = document.getElementById(item.row_id);
    const value = document.getElementById(item.value_id);
    if (row && panel.contains(row) && value && row.contains(value)) {
      retained.set(item.row_id, {hidden: row.hidden, text: value.textContent,
        title: value.title, className: value.className});
    }
  }
  panel.innerHTML = items.map(item => {
    const valueId = item?.value_id || '';
    const valueClass = ['value', item?.value_class || ''].filter(Boolean).join(' ');
    const rowId = item?.row_id ? ` id="${esc(item.row_id)}"` : '';
    const hidden = item?.initially_hidden ? ' hidden' : '';
    return `<div class="stat-item"${rowId}${hidden}><span class="label">${esc(item?.label || '')}</span><span class="${esc(valueClass)}" id="${esc(valueId)}">${esc(item?.placeholder || placeholder || '—')}</span></div>`;
  }).join('');
  for (const item of items) {
    const state = retained.get(item?.row_id);
    if (!state) continue;
    const row = document.getElementById(item.row_id);
    const value = document.getElementById(item.value_id);
    row.hidden = state.hidden;
    value.textContent = state.text;
    value.title = state.title;
    value.className = state.className;
  }
}

function _renderInfoStatsPanels() {
  const cfg = getUiInfoStatsConfig();
  if (!cfg) return;
  _renderInfoStatItems('statusPanel', cfg.status_items, cfg.placeholder);
  _renderInfoStatItems('tokenPanel', cfg.token_items, cfg.placeholder);
}
