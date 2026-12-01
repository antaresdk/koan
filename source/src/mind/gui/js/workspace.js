// ═══════════════════════════════════════════════════
//  Central workspace: Chat | Channels | Resource Graph
// ═══════════════════════════════════════════════════
const workspaceMgr = (() => {
  let _active = 'chat';
  let _navigationVersion = 0;
  let _conversation = 'chat';
  let _composerContext = 'chat';
  const _drafts = new Map();

  function _tabsRoot() {
    return document.getElementById('workspaceTabs');
  }

  const _PANEL_IDS = {
    inbox: 'tabInbox',
    chat: 'workspacePanelChat',
    channels: 'workspacePanelChat',
    'resource-graph': 'workspacePanelResourceGraph',
    satellites: 'tabSatellites',
    connections: 'tabConnections',
    settings: 'tabSettings',
    stacks: 'tabStacks',
    userrequests: 'tabUserRequests',
    kernel: 'tabKernel',
    entities: 'tabEntities',
    insights: 'tabInsights',
    modules: 'tabModules',
    info: 'tabInfo',
    privacy: 'workspacePanelPrivacy',
    person: 'workspacePanelPerson',
  };
  function _panel(name) {
    const id = _PANEL_IDS[name];
    return id ? document.getElementById(id) : null;
  }

  function _label(key, fallback) {
    if (typeof _uiLabel === 'function') {
      return _uiLabel({
        title_i18n: {
          en: {
            chat: 'Chat',
            channels: 'Channels',
            'resource-graph': 'Resource graph',
          }[key],
          ru: {
            chat: 'Чат',
            channels: 'Каналы',
            'resource-graph': 'Граф ресурсов',
          }[key],
        },
        title: fallback,
      });
    }
    return fallback;
  }

  function _saveDraft() {
    const inp = document.getElementById('input');
    if (inp) _drafts.set(_composerContext, {
      value: inp.value,
      start: inp.selectionStart,
      end: inp.selectionEnd,
      direction: inp.selectionDirection,
    });
  }

  function setComposerContext(channelKey = null) {
    const next = channelKey === null ? 'chat' : `channel:${channelKey}`;
    if (next === _composerContext) return;
    _saveDraft();
    _composerContext = next;
    const inp = document.getElementById('input');
    if (!inp) return;
    const draft = _drafts.get(next);
    inp.value = draft?.value || '';
    if (draft) inp.setSelectionRange(draft.start, draft.end, draft.direction);
    if (typeof autoResize === 'function') autoResize(inp);
  }

  function _renderTabs() {
    const root = _tabsRoot();
    if (!root || root.childElementCount) return;
    const specs = [
      ['chat', _label('chat', 'Чат')],
      ['channels', _label('channels', 'Каналы')],
      ['resource-graph', _label('resource-graph', 'Граф ресурсов')],
    ];
    root.innerHTML = specs.map(([id, title]) => (
      `<button type="button" class="workspace-tab" data-workspace="${id}" aria-selected="false">${esc(title)}</button>`
    )).join('');
    root.querySelectorAll('[data-workspace]').forEach((btn) => {
      btn.addEventListener('click', () => open(btn.getAttribute('data-workspace')));
    });
  }

  function _syncPanels() {
    const channelsPlaceholder = document.getElementById('workspaceChannelsPlaceholder');
    new Set(Object.values(_PANEL_IDS)).forEach(id => {
      const panel = document.getElementById(id);
      if (!panel) return;
      const active = id === _PANEL_IDS[_active];
      panel.classList.toggle('active', active);
      panel.hidden = !active;
    });
    if (channelsPlaceholder) {
      const hidePlaceholder = _active !== 'channels'
        || (typeof channelsMgr !== 'undefined'
          && typeof channelsMgr.activeChannelKey === 'function'
          && channelsMgr.activeChannelKey());
      channelsPlaceholder.hidden = hidePlaceholder;
    }
    const settingsNav = document.getElementById('settingsSubnav');
    if (settingsNav) settingsNav.hidden = _active !== 'settings';
    const root = _tabsRoot();
    if (root) {
      root.querySelectorAll('[data-workspace]').forEach((btn) => {
        const active = btn.getAttribute('data-workspace') === _active;
        btn.classList.toggle('active', active);
        btn.setAttribute('aria-selected', active ? 'true' : 'false');
      });
    }
  }

  function open(name, options = {}) {
    let target = Object.hasOwn(_PANEL_IDS, name) ? name : 'chat';
    if (target === 'person' && !_panel('person')?.querySelector('#entityDetailPanel')) target = _conversation;
    const changed = _active !== target;
    if (changed) ++_navigationVersion;
    _saveDraft();

    if (target === 'chat' && typeof channelsMgr !== 'undefined' && typeof channelsMgr.exitChannelView === 'function') {
      channelsMgr.exitChannelView();
    }
    if (target === 'chat') setComposerContext();

    _active = target;
    if (target === 'chat' || target === 'channels') _conversation = target;
    _syncPanels();
    if (changed && options.focus !== false) {
      _panel(target)?.querySelector('[data-workspace-heading]')?.focus({preventScroll: true});
    }

    if (target === 'resource-graph' && (changed || options.refresh)) {
      if (typeof resourceGraphMgr !== 'undefined' && resourceGraphMgr.load) {
        resourceGraphMgr.load(options);
      }
      return;
    }

  }

  function active() {
    return _active;
  }

  function init() {
    _renderTabs();
    _syncPanels();
  }

  function forSidebarTab(tab) {
    if (tab === 'resourcegraph') return 'resource-graph';
    return Object.hasOwn(_PANEL_IDS, tab) ? tab : null;
  }

  function resumeConversation() { open(_conversation); }

  function navigationVersion() { return _navigationVersion; }

  return {init, open, active, navigationVersion, forSidebarTab, resumeConversation, setComposerContext};
})();

window.workspaceMgr = workspaceMgr;
