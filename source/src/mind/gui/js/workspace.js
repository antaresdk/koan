// ═══════════════════════════════════════════════════
//  Central workspace: Chat | Channels | Resource Graph
// ═══════════════════════════════════════════════════
const workspaceMgr = (() => {
  const _WORKSPACES = ['chat', 'channels', 'resource-graph'];
  let _active = 'chat';
  let _chatDraft = '';

  function _tabsRoot() {
    return document.getElementById('workspaceTabs');
  }

  const _PANEL_IDS = {
    chat: 'workspacePanelChat',
    channels: 'workspacePanelChat',
    'resource-graph': 'workspacePanelResourceGraph',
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

  function _saveChatDraft() {
    const inp = document.getElementById('input');
    if (inp) _chatDraft = String(inp.value || '');
  }

  function _restoreChatDraft() {
    const inp = document.getElementById('input');
    if (inp && _chatDraft) inp.value = _chatDraft;
    if (typeof autoResize === 'function' && inp) autoResize(inp);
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
    const showConversation = _active === 'chat' || _active === 'channels';
    const chatPanel = document.getElementById('workspacePanelChat');
    const graphPanel = document.getElementById('workspacePanelResourceGraph');
    const channelsPlaceholder = document.getElementById('workspaceChannelsPlaceholder');
    if (chatPanel) {
      chatPanel.classList.toggle('active', showConversation);
      chatPanel.hidden = !showConversation;
    }
    if (graphPanel) {
      const active = _active === 'resource-graph';
      graphPanel.classList.toggle('active', active);
      graphPanel.hidden = !active;
    }
    if (channelsPlaceholder) {
      const hidePlaceholder = _active !== 'channels'
        || (typeof channelsMgr !== 'undefined'
          && typeof channelsMgr.activeChannelKey === 'function'
          && channelsMgr.activeChannelKey());
      channelsPlaceholder.hidden = hidePlaceholder;
    }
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
    const target = _WORKSPACES.includes(name) ? name : 'chat';
    if (_active === 'chat' && target !== 'chat') _saveChatDraft();
    if (target === 'chat' && _active !== 'chat') _restoreChatDraft();

    if (target === 'chat' && typeof channelsMgr !== 'undefined' && typeof channelsMgr.exitChannelView === 'function') {
      channelsMgr.exitChannelView();
    }

    _active = target;
    _syncPanels();

    if (target === 'resource-graph') {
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

  return {init, open, active, _saveChatDraft};
})();

window.workspaceMgr = workspaceMgr;
