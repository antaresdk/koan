// ═══════════════════════════════════════════════════
//  UI Manifest (server-driven sidebar tabs)
// ═══════════════════════════════════════════════════

let uiManifest = null;

const _uiManifestData = window.__koanUiManifestData || {};
const _fallbackManifest = _uiManifestData.fallbackManifest || {
  tabs: [],
  panes: {},
  chrome: {},
  components: [],
};
const _profileChromeVisibilityDefaults = _uiManifestData.profileChromeVisibilityDefaults || {
  desktop: {},
  mobile: {},
  satellite: {},
};
const _profileChromeOverrides = _uiManifestData.profileChromeOverrides || {};
const _profileComponentOverrides = _uiManifestData.profileComponentOverrides || {};

function _deepMergeUiConfig(target, source) {
  if (!target || !source || typeof target !== 'object' || typeof source !== 'object') return target;
  for (const [key, value] of Object.entries(source)) {
    const current = target[key];
    if (
      current && value &&
      typeof current === 'object' && typeof value === 'object' &&
      !Array.isArray(current) && !Array.isArray(value)
    ) {
      _deepMergeUiConfig(current, value);
    } else {
      target[key] = _cloneUiValue(value);
    }
  }
  return target;
}

function _cloneUiValue(value) {
  if (Array.isArray(value)) return value.map(_cloneUiValue);
  if (value && typeof value === 'object') {
    const copy = {};
    for (const [key, item] of Object.entries(value)) {
      copy[key] = _cloneUiValue(item);
    }
    return copy;
  }
  return value;
}

function _applyManifestProfileOverrides(manifest, profile) {
  const chrome = manifest?.chrome;
  const chromeOverrides = _profileChromeOverrides[profile] || {};
  if (chrome && typeof chrome === 'object') {
    for (const [key, override] of Object.entries(chromeOverrides)) {
      const cfg = chrome[key];
      if (!cfg || typeof cfg !== 'object') continue;
      _deepMergeUiConfig(cfg, override);
    }
  }

  const componentOverrides = _profileComponentOverrides[profile] || {};
  if (Array.isArray(manifest?.components)) {
    for (const component of manifest.components) {
      if (!component || typeof component !== 'object') continue;
      const override = componentOverrides[component.slot];
      if (override && typeof override === 'object') {
        _deepMergeUiConfig(component, override);
      }
    }
  }
}

function _buildUiTabState(manifest) {
  const tabs = Array.isArray(manifest?.tabs) ? manifest.tabs : [];
  const paneMap = {};
  const configMap = {};
  for (const tab of tabs) {
    if (!tab?.id || !tab?.pane_id || tab.visible === false) continue;
    paneMap[tab.id] = tab.pane_id;
    configMap[tab.id] = tab;
  }
  return { paneMap, configMap };
}

const _fallbackUiTabState = _buildUiTabState(_fallbackManifest);
const _defaultTabPaneMap = { ..._fallbackUiTabState.paneMap };
let _uiTabPaneMap = { ..._fallbackUiTabState.paneMap };
let _uiTabConfigMap = { ..._fallbackUiTabState.configMap };

function getUiTabPaneMap() {
  return _uiTabPaneMap;
}

function getUiTabConfig(tabId) {
  return _uiTabConfigMap[tabId] || _fallbackUiTabState.configMap[tabId] || null;
}

function getUiDeveloperToolsConfig() {
  return uiManifest?.developer_tools || _fallbackManifest?.developer_tools || null;
}

function isUiDeveloperToolsEnabled() {
  return getUiDeveloperToolsConfig()?.enabled === true;
}

function getUiDebugRoute(pathname) {
  const path = pathname || (typeof window !== 'undefined' ? window.location.pathname : '');
  const routes = getUiDeveloperToolsConfig()?.routes;
  if (!Array.isArray(routes)) return null;
  return routes.find(route => route?.path === path) || null;
}

function isUiDebugRouteActive(tabId) {
  const route = getUiDebugRoute();
  if (!route) return false;
  return tabId ? route.tab_id === tabId : true;
}

function getUiPaneConfig(paneId) {
  return uiManifest?.panes?.[paneId] || _fallbackManifest?.panes?.[paneId] || null;
}

function getClientUiCapabilities() {
  return {
    supports_icons: true,
    supports_tab_badges: true,
    supports_streaming: typeof EventSource !== 'undefined',
  };
}

function detectClientProfile() {
  try {
    const params = new URLSearchParams(window.location.search);
    const override = params.get('profile');
    if (override && ['desktop', 'mobile', 'satellite'].includes(override)) {
      return override;
    }
  } catch (e) {
    // ignore
  }
  // AndroidShell JS interface присутствует только в satellite WebView.
  try {
    if (typeof window !== 'undefined' && typeof window.AndroidShell !== 'undefined') {
      return 'satellite';
    }
  } catch (e) {
    // ignore
  }
  // Android WebView: window.innerWidth often = 0 при первом скрипте до layout pass.
  // UA-детект надёжнее для thin-клиента (satellite).
  try {
    const ua = (typeof navigator !== 'undefined' && navigator.userAgent) || '';
    if (/Android/i.test(ua) && /Mobile/i.test(ua)) {
      return 'mobile';
    }
  } catch (e) {
    // ignore
  }
  try {
    if (typeof window !== 'undefined' && window.matchMedia) {
      if (window.matchMedia('(min-width: 769px)').matches) {
        return 'desktop';
      }
    }
  } catch (e) {
    // ignore
  }
  try {
    if (typeof window !== 'undefined' && window.innerWidth && window.innerWidth <= 768) {
      return 'mobile';
    }
  } catch (e) {
    // ignore
  }
  return 'desktop';
}

let _currentUiProfile = 'desktop';
let _uiProfileResyncInFlight = false;

function getCurrentUiProfile() {
  return _currentUiProfile;
}

function _hasExplicitUiProfileOverride() {
  try {
    const override = new URLSearchParams(window.location.search).get('profile');
    return Boolean(override && ['desktop', 'mobile', 'satellite'].includes(override));
  } catch (e) {
    return false;
  }
}

async function _resyncUiProfileFromViewportIfNeeded() {
  if (_hasExplicitUiProfileOverride()) return;
  const next = detectClientProfile();
  if (next === _currentUiProfile) return;
  _uiProfileResyncInFlight = true;
  try {
    await loadUiManifest();
    const sidebar = document.getElementById('sidebar');
    if (sidebar && next === 'desktop') sidebar.classList.remove('collapsed');
  } finally {
    _uiProfileResyncInFlight = false;
  }
}

function getUiChromeConfig(key) {
  if (uiManifest?.chrome?.[key]) return uiManifest.chrome[key];
  return _fallbackManifest?.chrome?.[key] || null;
}

function getUiComposerContextConfig() {
  return getUiChromeConfig('composer')?.context_attachments || null;
}

function getUiBackgroundActivityConfig() {
  return getUiComponentConfig('background_activity_ui') || null;
}

function getUiUserRequestConfig() {
  return getUiComponentConfig('user_request_ui') || null;
}

function getUiInfoStatsConfig() {
  return getUiComponentConfig('info_stats_ui') || null;
}

function getUiSettingsConfig() {
  return getUiComponentConfig('settings_ui') || null;
}

function getUiSidebarConfig() {
  return getUiComponentConfig('sidebar_ui') || null;
}

function getUiManagersConfig() {
  return getUiComponentConfig('managers_ui') || null;
}

function getUiModeCatalogConfig() {
  return getUiComponentConfig('mode_catalog') || null;
}

function getUiModeConfig(modeId) {
  const modes = getUiModeCatalogConfig()?.modes;
  if (!Array.isArray(modes)) return null;
  return modes.find(mode => mode?.id === modeId) || null;
}

function getUiAskUserConfig() {
  return getUiComponentConfig('ask_user_ui') || null;
}

function getUiEntityUiConfig() {
  return getUiComponentConfig('entity_ui_enums') || null;
}

function getUiEntityStatusConfig(status) {
  return getUiEntityUiConfig()?.statuses?.[status] || null;
}

function getUiEntityPriorityConfig(priority) {
  return getUiEntityUiConfig()?.priorities?.[priority] || null;
}

function getUiBalanceLevelConfig(level) {
  return getUiEntityUiConfig()?.balance_levels?.[level] || null;
}

function getUiEntityEnumList(key) {
  const list = getUiEntityUiConfig()?.[key];
  return Array.isArray(list) ? list : [];
}

function getUiPairStateConfig(state) {
  return getUiEntityUiConfig()?.pair_states?.[state] || null;
}

function getUiProjectStatusConfig(status) {
  return getUiEntityUiConfig()?.project_statuses?.[status] || null;
}

function getUiComponentConfig(slot) {
  if (Array.isArray(uiManifest?.components)) {
    const found = uiManifest.components.find(component => component?.slot === slot);
    if (found) return found;
  }
  if (Array.isArray(_fallbackManifest?.components)) {
    return _fallbackManifest.components.find(component => component?.slot === slot) || null;
  }
  return null;
}

function _applyChromeProfileDefaults(manifest, profile) {
  const chrome = manifest?.chrome;
  if (!chrome || typeof chrome !== 'object') return;
  const defaults = _profileChromeVisibilityDefaults[profile] || _profileChromeVisibilityDefaults.desktop;
  for (const [key, visible] of Object.entries(defaults)) {
    const cfg = chrome[key];
    if (!cfg || typeof cfg !== 'object' || cfg.visible !== undefined) continue;
    cfg.visible = visible;
  }
}

function isUiTabPresent(tabId) {
  return Boolean(_uiTabConfigMap?.[tabId]);
}

function _applyUiProfileRoot(profile) {
  const value = profile || 'desktop';
  const root = document.documentElement;
  root.dataset.uiProfile = value;
  root.classList.remove('ui-profile-desktop', 'ui-profile-mobile', 'ui-profile-satellite');
  root.classList.add('ui-profile-' + value);
  if (value === 'desktop') {
    const sb = document.getElementById('sidebar');
    if (sb) delete sb.dataset.mobileInitDone;
  }
  const viewport = document.querySelector('meta[name="viewport"]');
  if (viewport) {
    viewport.setAttribute('content', 'width=device-width, initial-scale=1');
  }
}

async function loadUiManifest() {
  _currentUiProfile = detectClientProfile();
  _applyUiProfileRoot(_currentUiProfile);
  const url = _currentUiProfile && _currentUiProfile !== 'desktop'
    ? '/api/ui/manifest?profile=' + encodeURIComponent(_currentUiProfile)
    : '/api/ui/manifest';
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error('Manifest HTTP ' + response.status);
    uiManifest = await response.json();
    _applyManifestProfileOverrides(uiManifest, _currentUiProfile);
    _applyChromeProfileDefaults(uiManifest, _currentUiProfile);
    if (typeof refreshFeedUiEnums === 'function') refreshFeedUiEnums();
    _renderSidebarTabsFromManifest(uiManifest);
    renderChromeFromManifest(uiManifest);
    if (typeof applyUiDocumentLocale === 'function') applyUiDocumentLocale(uiManifest);
    if (typeof settingsMgr !== 'undefined' && settingsMgr && typeof settingsMgr.render === 'function') {
      settingsMgr.render();
    }
    if (typeof inboxMgr !== 'undefined' && inboxMgr && typeof inboxMgr.renderFilters === 'function') {
      inboxMgr.renderFilters();
    }
    _bindUiProfileViewportSync();
    return uiManifest;
  } catch (error) {
    console.warn('loadUiManifest failed, using fallback map', error);
    uiManifest = _cloneUiValue(_fallbackManifest);
    _uiTabPaneMap = { ..._defaultTabPaneMap };
    _applyManifestProfileOverrides(uiManifest, _currentUiProfile);
    _applyChromeProfileDefaults(uiManifest, _currentUiProfile);
    if (typeof refreshFeedUiEnums === 'function') refreshFeedUiEnums();
    _renderSidebarTabsFromManifest(uiManifest);
    renderChromeFromManifest(uiManifest);
    if (typeof applyUiDocumentLocale === 'function') applyUiDocumentLocale(uiManifest);
    _bindUiProfileViewportSync();
    return uiManifest;
  }
}

function _bindUiProfileViewportSync() {
  if (typeof window === 'undefined' || _uiProfileResyncInFlight) return;
  if (!window.__koanUiProfileResizeBound) {
    window.__koanUiProfileResizeBound = true;
    let resizeTimer = null;
    window.addEventListener('resize', () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        _resyncUiProfileFromViewportIfNeeded();
      }, 150);
    });
  }
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      _resyncUiProfileFromViewportIfNeeded();
    });
  });
}

function applyUiDocumentLocale(manifest) {
  const locale = typeof getActiveUiLocale === 'function'
    ? getActiveUiLocale(manifest)
    : 'ru';
  if (typeof document !== 'undefined' && document.documentElement) {
    document.documentElement.lang = locale;
    document.documentElement.dir = locale === 'ar' ? 'rtl' : 'ltr';
  }
}

async function validateUiManifest(clientName = 'koan_web') {
  try {
    const response = await fetch('/api/ui/validate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        client: clientName,
        profile: _currentUiProfile,
        capabilities: getClientUiCapabilities(),
      }),
    });
    if (!response.ok) throw new Error('Validate HTTP ' + response.status);

    function getFeedDisplayUiConfig() {
      return getUiComponentConfig('feed_display_ui') || null;
    }
    const result = await response.json();
    if (!result.ok) {
      console.warn('UI capability mismatch:', result.missing || []);
    }
    return result;
  } catch (error) {
    console.warn('validateUiManifest failed', error);
    return { ok: false, missing: ['validation_unavailable'] };
  }
}

function setSidebarTabBadge(tabId, count) {
  const btn = document.querySelector('.sidebar-tabs button[data-tab="' + tabId + '"]');
  if (!btn) return;

  let badge = btn.querySelector('.tab-badge');
  const n = Number(count || 0);
  if (n > 0) {
    if (!badge) {
      badge = document.createElement('span');
      badge.className = 'tab-badge';
      btn.appendChild(badge);
    }
    badge.textContent = String(n);
  } else if (badge) {
    badge.remove();
  }
}