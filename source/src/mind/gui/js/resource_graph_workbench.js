// ═══════════════════════════════════════════════════
//  Resource Graph Workbench (Cytoscape + inspector)
// ═══════════════════════════════════════════════════
const resourceGraphWorkbench = (() => {
  const MAX_ELEMENTS_DESKTOP = 200;
  const MAX_ELEMENTS_MOBILE = 80;
  const GROUP_PREFIX = 'group:surfaces:';
  const SURFACE_PREFIX = 'surface:';
  const DEFAULT_KINDS = ['device', 'application', 'account', 'service', 'website', 'workspace'];

  let _graph = null;
  let _cy = null;
  let _loading = false;
  let _selected = null;
  let _search = '';
  let _layoutName = 'breadthfirst';
  let _renderMode = 'overview';
  let _focusNodeId = null;
  let _focusSurfaceId = null;
  let _filtersOpen = false;
  let _inspectorSnap = 'half';
  const _filters = {
    kinds: new Set(DEFAULT_KINDS),
    hasScreenshots: false,
    status: '',
  };

  function _main() {
    return document.getElementById('resourceGraphMain');
  }

  function _detail() {
    return document.getElementById('resourceGraphDetail');
  }

  function _profile() {
    return typeof _currentUiProfile !== 'undefined' ? _currentUiProfile : 'desktop';
  }

  function _isSatelliteProfile() {
    return _profile() === 'satellite' || typeof window.AndroidShell !== 'undefined';
  }

  function _isBoundedGraphProfile() {
    const profile = _profile();
    return profile === 'mobile' || profile === 'satellite';
  }

  function _useTouchInspector() {
    return _isSatelliteProfile() || _profile() === 'mobile';
  }

  function _maxElements() {
    return _isBoundedGraphProfile() ? MAX_ELEMENTS_MOBILE : MAX_ELEMENTS_DESKTOP;
  }

  function _manifestWorkbenchCopy() {
    const pane = typeof getUiPaneConfig === 'function'
      ? getUiPaneConfig('tabResourceGraph')
      : null;
    if (pane?.workbench_copy) return pane.workbench_copy;
    const panes = (typeof _fallbackManifest !== 'undefined' && _fallbackManifest.panes) || {};
    return panes.tabResourceGraph?.workbench_copy || {};
  }

  function _wbCopy(key, en, ru) {
    const row = _manifestWorkbenchCopy()[key];
    if (row && typeof _uiLabel === 'function') {
      return _uiLabel(row);
    }
    if (typeof _uiLabel === 'function') {
      return _uiLabel({title_i18n: {en, ru}, title: ru});
    }
    return ru;
  }

  function _matchesSearch(text) {
    const q = String(_search || '').trim().toLowerCase();
    if (!q) return true;
    return String(text || '').toLowerCase().includes(q);
  }

  function _nodePassesFilters(node) {
    const kind = String(node.node_kind || '').trim().toLowerCase();
    if (_filters.kinds.size && kind && !_filters.kinds.has(kind)) return false;
    if (_filters.hasScreenshots && Number(node.screenshot_count || 0) <= 0) return false;
    const status = String(_filters.status || '').trim().toLowerCase();
    if (status) {
      const rowStatus = String(node.lifecycle_state || node.status || '').trim().toLowerCase();
      if (rowStatus !== status) return false;
    }
    return true;
  }

  function _surfacePassesFilters(surface) {
    if (_filters.hasScreenshots && Number(surface.screenshot_count || 0) <= 0) return false;
    const status = String(_filters.status || '').trim().toLowerCase();
    if (status && String(surface.status || '').trim().toLowerCase() !== status) return false;
    return true;
  }

  function _effectiveRenderMode(graph) {
    if (_renderMode === 'transition-focus' && _focusSurfaceId) return 'transition-focus';
    if (_renderMode === 'expanded-node' && _focusNodeId) return 'expanded-node';
    const apiMode = String(graph?.mode || 'full');
    if (apiMode === 'node_detail') return 'expanded-node';
    if (apiMode === 'overview') return 'overview';
    return 'overview';
  }

  function toCytoscapeElements(graph, options = {}) {
    const maxElements = options.maxElements || _maxElements();
    const mode = options.mode || _effectiveRenderMode(graph);
    const focusNodeId = options.focusNodeId || _focusNodeId || graph?.focus_node_id || '';
    const focusSurfaceId = options.focusSurfaceId || _focusSurfaceId || '';
    const nodes = Array.isArray(graph?.nodes) ? graph.nodes : [];
    const edges = Array.isArray(graph?.edges) ? graph.edges : [];
    const surfaces = Array.isArray(graph?.surfaces) ? graph.surfaces : [];
    const groups = graph?.surface_groups || {};
    const transitions = Array.isArray(graph?.transitions) ? graph.transitions : [];
    const elements = [];
    const nodeIds = new Set();
    let budget = maxElements;

    const addNode = (row) => {
      if (budget <= 0) return false;
      budget -= 1;
      elements.push({data: row});
      nodeIds.add(row.id);
      return true;
    };

    const addEdge = (row) => {
      if (budget <= 0) return false;
      if (!nodeIds.has(row.source) || !nodeIds.has(row.target)) return false;
      budget -= 1;
      elements.push({data: row});
      return true;
    };

    if (mode === 'transition-focus' && focusSurfaceId) {
      const surface = surfaces.find((s) => s.surface_id === focusSurfaceId);
      const label = surface?.surface_kind || 'surface';
      if (_matchesSearch(`${label} ${focusSurfaceId}`)) {
        addNode({
          id: `${SURFACE_PREFIX}${focusSurfaceId}`,
          label: String(label).slice(0, 40),
          kind: 'surface',
          type: 'surface',
        });
      }
      transitions.forEach((tr) => {
        if (tr.to_surface_id !== focusSurfaceId && tr.from_surface_id !== focusSurfaceId) return;
        const other = tr.to_surface_id === focusSurfaceId ? tr.from_surface_id : tr.to_surface_id;
        const sid = `${SURFACE_PREFIX}${other}`;
        if (_matchesSearch(other)) {
          addNode({id: sid, label: String(other).slice(0, 32), kind: 'surface', type: 'surface'});
        }
        const edgeId = `tr:${tr.from_surface_id}->${tr.to_surface_id}`;
        addEdge({
          id: edgeId,
          source: `${SURFACE_PREFIX}${tr.from_surface_id}`,
          target: `${SURFACE_PREFIX}${tr.to_surface_id}`,
          label: tr.trigger || 'transition',
          type: 'transition',
        });
      });
      return elements;
    }

    if (mode === 'expanded-node' && focusNodeId) {
      const visible = new Set([focusNodeId]);
      nodes.forEach((node) => {
        if (node.node_id === focusNodeId || node.parent_node_id === focusNodeId) {
          visible.add(node.node_id);
        }
      });
      nodes.forEach((node) => {
        let current = node.parent_node_id;
        while (current) {
          if (visible.has(node.node_id)) visible.add(current);
          const parent = nodes.find((n) => n.node_id === current);
          current = parent?.parent_node_id;
        }
      });
      nodes.forEach((node) => {
        if (!visible.has(node.node_id) || !_nodePassesFilters(node)) return;
        const label = node.label || node.node_id;
        if (!_matchesSearch(`${label} ${node.node_id} ${node.node_kind}`)) return;
        addNode({
          id: node.node_id,
          label: String(label).slice(0, 48),
          kind: node.node_kind || 'node',
          parent: node.parent_node_id || '',
          type: 'resource',
        });
      });
      surfaces.forEach((surface) => {
        if (surface.belongs_to_node_id !== focusNodeId || !_surfacePassesFilters(surface)) return;
        const sid = `${SURFACE_PREFIX}${surface.surface_id}`;
        if (!_matchesSearch(`${surface.surface_kind} ${surface.surface_id}`)) return;
        addNode({
          id: sid,
          label: String(surface.surface_kind || 'surface').slice(0, 40),
          kind: 'surface',
          type: 'surface',
        });
      });
      edges.forEach((edge) => {
        if (!visible.has(edge.source_node_id) || !visible.has(edge.target_node_id)) return;
        const id = `${edge.source_node_id}->${edge.target_node_id}:${edge.edge_kind || 'edge'}`;
        if (!_matchesSearch(id)) return;
        addEdge({
          id,
          source: edge.source_node_id,
          target: edge.target_node_id,
          label: edge.edge_kind || '',
          type: 'edge',
        });
      });
      return elements;
    }

    nodes.forEach((node) => {
      if (!_nodePassesFilters(node)) return;
      const label = node.label || node.node_id;
      if (!_matchesSearch(`${label} ${node.node_id} ${node.node_kind}`)) return;
      addNode({
        id: node.node_id,
        label: String(label).slice(0, 48),
        kind: node.node_kind || 'node',
        parent: node.parent_node_id || '',
        type: 'resource',
      });
    });

    const groupSource = Object.keys(groups).length ? groups : _surfaceGroupsFromNodes(nodes);
    Object.entries(groupSource).forEach(([parentId, count]) => {
      if (budget <= 0) return;
      const gid = `${GROUP_PREFIX}${parentId}`;
      if (!_matchesSearch(`${parentId} surfaces`)) return;
      addNode({
        id: gid,
        label: `${_wbCopy('surfaces', 'Surfaces', 'Поверхности')} (${Number(count || 0)})`,
        kind: 'surface_group',
        parent: parentId,
        type: 'group',
      });
    });

    edges.forEach((edge) => {
      if (budget <= 0) return;
      const id = `${edge.source_node_id}->${edge.target_node_id}:${edge.edge_kind || 'edge'}`;
      if (!_matchesSearch(id)) return;
      addEdge({
        id,
        source: edge.source_node_id,
        target: edge.target_node_id,
        label: edge.edge_kind || '',
        type: 'edge',
      });
    });

    return elements;
  }

  function _surfaceGroupsFromNodes(nodes) {
    const out = {};
    nodes.forEach((node) => {
      const count = Number(node.surface_count || 0);
      if (count > 0) out[node.node_id] = count;
    });
    return out;
  }

  function _destroyCy() {
    if (_cy) {
      _cy.destroy();
      _cy = null;
    }
  }

  function _syncInspectorSheet() {
    const panel = _detail();
    if (!panel) return;
    panel.classList.toggle('rg-inspector-sheet', _profile() === 'mobile');
    panel.dataset.snap = _useTouchInspector() ? _inspectorSnap : '';
  }

  function _closeInspector() {
    const panel = _detail();
    if (panel) {
      panel.hidden = true;
      panel.classList.remove('rg-inspector--half', 'rg-inspector--full');
    }
    _selected = null;
    _focusSurfaceId = null;
    _renderMode = String(_graph?.mode || 'overview') === 'full' ? 'overview' : (_graph?.mode || 'overview');
    _cy?.$(':selected').unselect();
  }

  function _renderFilterSheet() {
    const sheet = document.getElementById('resourceGraphFilterSheet');
    if (!sheet) return;
    const kindChecks = DEFAULT_KINDS.map((kind) => {
      const on = _filters.kinds.has(kind);
      return `<label class="rg-filter-chip"><input type="checkbox" data-kind="${esc(kind)}"${on ? ' checked' : ''}> ${esc(kind)}</label>`;
    }).join('');
    sheet.innerHTML = `
      <div class="rg-filter-sheet-head">
        <span>${esc(_wbCopy('filters', 'Filters', 'Фильтры'))}</span>
        <button type="button" class="btn rg-btn" id="resourceGraphFilterClose" aria-label="${esc(_wbCopy('close', 'Close', 'Закрыть'))}">✕</button>
      </div>
      <div class="rg-filter-sheet-body">
        <div class="rg-filter-group">${kindChecks}</div>
        <label class="rg-filter-chip"><input type="checkbox" id="resourceGraphFilterShots"${_filters.hasScreenshots ? ' checked' : ''}> ${_wbCopy('screenshots', 'Screenshots', 'Скриншоты')}</label>
        <input type="text" class="rg-search" id="resourceGraphFilterStatus" placeholder="status" value="${esc(_filters.status)}">
      </div>`;
    sheet.querySelector('#resourceGraphFilterClose')?.addEventListener('click', () => {
      sheet.hidden = true;
      _filtersOpen = false;
    });
    sheet.querySelectorAll('[data-kind]').forEach((inp) => {
      inp.addEventListener('change', () => {
        const kind = inp.getAttribute('data-kind');
        if (!kind) return;
        if (inp.checked) _filters.kinds.add(kind);
        else _filters.kinds.delete(kind);
        renderGraph();
      });
    });
    sheet.querySelector('#resourceGraphFilterShots')?.addEventListener('change', (e) => {
      _filters.hasScreenshots = Boolean(e.target.checked);
      renderGraph();
    });
    sheet.querySelector('#resourceGraphFilterStatus')?.addEventListener('input', (e) => {
      _filters.status = e.target.value;
      renderGraph();
    });
  }

  function _renderToolbar() {
    const bar = document.getElementById('resourceGraphToolbar');
    if (!bar) return;
    const satellite = _isSatelliteProfile();
    bar.innerHTML = `
      <div class="rg-toolbar-row rg-toolbar-primary">
        <input type="search" class="rg-search" id="resourceGraphSearch"
          placeholder="${esc(_wbCopy('search', 'Search graph', 'Поиск в графе'))}"
          value="${esc(_search)}" aria-label="${esc(_wbCopy('search', 'Search graph', 'Поиск в графе'))}">
        <button type="button" class="btn rg-btn" id="resourceGraphFilters"
          aria-label="${esc(_wbCopy('filters', 'Filters', 'Фильтры'))}">${esc(_wbCopy('filters', 'Filters', 'Фильтры'))}</button>
        <button type="button" class="btn rg-btn" id="resourceGraphFit" aria-label="${esc(_wbCopy('fit', 'Fit', 'Вписать'))}">${esc(_wbCopy('fit', 'Fit', 'Вписать'))}</button>
        <button type="button" class="btn rg-btn" id="resourceGraphReset" aria-label="${esc(_wbCopy('reset', 'Reset', 'Сброс'))}">${esc(_wbCopy('reset', 'Reset', 'Сброс'))}</button>
        <button type="button" class="btn rg-btn" id="resourceGraphRefresh" aria-label="${esc(_wbCopy('refresh', 'Refresh', 'Обновить'))}">${esc(_wbCopy('refresh', 'Refresh', 'Обновить'))}</button>
        <select class="btn rg-btn" id="resourceGraphLayout" aria-label="Layout">
          <option value="breadthfirst">hierarchy</option>
          <option value="cose">force</option>
          <option value="grid">grid</option>
        </select>
      </div>
      <div class="rg-toolbar-row" id="resourceGraphSummaryHost"></div>
      ${satellite ? `<div class="rg-mobile-zoom" id="resourceGraphMobileZoom">
        <button type="button" class="btn rg-btn" id="resourceGraphZoomIn" aria-label="Zoom in">+</button>
        <button type="button" class="btn rg-btn" id="resourceGraphZoomOut" aria-label="Zoom out">−</button>
      </div>` : ''}`;
    const summaryHost = bar.querySelector('#resourceGraphSummaryHost');
    if (summaryHost && _graph) summaryHost.innerHTML = _renderSummaryCards();

    bar.querySelector('#resourceGraphSearch')?.addEventListener('input', (e) => {
      _search = e.target.value;
      renderGraph();
    });
    bar.querySelector('#resourceGraphFilters')?.addEventListener('click', () => {
      const sheet = document.getElementById('resourceGraphFilterSheet');
      if (!sheet) return;
      sheet.hidden = !sheet.hidden;
      if (!sheet.hidden) _renderFilterSheet();
    });
    bar.querySelector('#resourceGraphFit')?.addEventListener('click', () => _cy?.fit(undefined, 40));
    bar.querySelector('#resourceGraphReset')?.addEventListener('click', () => {
      _search = '';
      _focusNodeId = null;
      _focusSurfaceId = null;
      _renderMode = 'overview';
      _filters.kinds = new Set(DEFAULT_KINDS);
      _filters.hasScreenshots = false;
      _filters.status = '';
      const inp = bar.querySelector('#resourceGraphSearch');
      if (inp) inp.value = '';
      _closeInspector();
      renderGraph();
      load();
    });
    bar.querySelector('#resourceGraphRefresh')?.addEventListener('click', () => load());
    bar.querySelector('#resourceGraphLayout')?.addEventListener('change', (e) => {
      _layoutName = e.target.value || 'breadthfirst';
      _runLayout();
    });
    bar.querySelector('#resourceGraphZoomIn')?.addEventListener('click', () => _cy?.zoom(_cy.zoom() * 1.2));
    bar.querySelector('#resourceGraphZoomOut')?.addEventListener('click', () => _cy?.zoom(_cy.zoom() * 0.85));
    _renderFilterSheet();
  }

  function _runLayout() {
    if (!_cy) return;
    const layout = _cy.layout({
      name: _layoutName,
      animate: false,
      directed: true,
      padding: 24,
    });
    layout.run();
  }

  function _renderSummaryCards() {
    const summary = _graph?.summary || {};
    const diag = _graph?.screenshot_diagnostics || {};
    return `<div class="rg-summary-cards" role="group" aria-label="Graph summary">
      <div class="rg-summary-card"><span>${esc(_wbCopy('devices', 'Devices', 'Устройства'))}</span><b>${Number(summary.devices || 0)}</b></div>
      <div class="rg-summary-card"><span>${esc(_wbCopy('apps', 'Apps', 'Приложения'))}</span><b>${Number(summary.applications || 0)}</b></div>
      <div class="rg-summary-card"><span>${esc(_wbCopy('surfaces', 'Surfaces', 'Поверхности'))}</span><b>${Number(summary.surfaces || 0)}</b></div>
      <div class="rg-summary-card"><span>${esc(_wbCopy('transitions', 'Transitions', 'Переходы'))}</span><b>${Number(summary.transitions || 0)}</b></div>
      <div class="rg-summary-card"><span>${esc(_wbCopy('screenshots', 'Screenshots', 'Скриншоты'))}</span><b>${Number(summary.screenshot_surfaces || 0)}</b></div>
      ${diag.surfaces_without_paths ? `<div class="rg-summary-card"><span>${esc(_wbCopy('no_shots', 'No screenshots', 'Нет скриншотов'))}</span><b>${Number(diag.surfaces_without_paths || 0)}</b></div>` : ''}
    </div>`;
  }

  function _renderFallback() {
    const box = document.getElementById('resourceGraphFallback');
    const cyEl = document.getElementById('resourceGraphCy');
    if (!box) return;
    box.hidden = false;
    if (cyEl) cyEl.style.display = 'none';
    const nodes = (_graph?.nodes || []).slice(0, 40);
    const summaryInToolbar = Boolean(document.getElementById('resourceGraphSummaryHost')?.childElementCount);
    box.innerHTML = `${summaryInToolbar ? '' : _renderSummaryCards()}
      <div class="mgr-empty">${esc(_wbCopy('empty_graph', 'Graph canvas unavailable', 'Canvas недоступен'))}</div>
      ${nodes.map((n) => `<div class="resource-graph-node" style="margin:4px 0">${esc(n.label || n.node_id)} <span class="resource-graph-node-kind">${esc(n.node_kind || '')}</span></div>`).join('')}`;
  }

  function _bindCyEvents() {
    if (!_cy) return;
    _cy.on('tap', 'node', (evt) => {
      const id = evt.target.id();
      if (String(id).startsWith(GROUP_PREFIX)) {
        expandNode(String(id).slice(GROUP_PREFIX.length));
        return;
      }
      if (String(id).startsWith(SURFACE_PREFIX)) {
        selectSurface(String(id).slice(SURFACE_PREFIX.length));
        return;
      }
      selectNode(id);
    });
    _cy.on('tap', 'edge', (evt) => {
      evt.target.select();
    });
    if (!_isBoundedGraphProfile()) {
      _cy.on('mouseover', 'edge', (evt) => evt.target.style('text-opacity', 1));
      _cy.on('mouseout', 'edge', (evt) => {
        if (!evt.target.selected()) evt.target.style('text-opacity', 0);
      });
    }
  }

  function renderGraph() {
    const root = document.getElementById('resourceGraphWorkbench');
    const cyEl = document.getElementById('resourceGraphCy');
    const fallback = document.getElementById('resourceGraphFallback');
    if (root) root.classList.remove('is-mobile');
    const summaryHost = document.getElementById('resourceGraphSummaryHost');
    if (summaryHost && _graph) summaryHost.innerHTML = _renderSummaryCards();

    if (!_graph || _graph.success === false) {
      _destroyCy();
      if (cyEl) {
        cyEl.innerHTML = `<div class="mgr-empty">${esc(_graph?.error || _wbCopy('empty_graph', 'No graph data', 'Нет данных графа'))}</div>`;
      }
      return;
    }
    if (typeof window.cytoscape !== 'function') {
      _renderFallback();
      return;
    }
    if (fallback) fallback.hidden = true;
    if (cyEl) {
      cyEl.style.display = 'block';
      cyEl.style.touchAction = 'none';
    }

    const elements = toCytoscapeElements(_graph, {
      maxElements: _maxElements(),
      mode: _effectiveRenderMode(_graph),
      focusNodeId: _focusNodeId,
      focusSurfaceId: _focusSurfaceId,
    });
    _destroyCy();
    const hideEdgeLabels = _isBoundedGraphProfile();
    _cy = window.cytoscape({
      container: cyEl,
      elements,
      style: [
        {
          selector: 'node',
          style: {
            label: 'data(label)',
            'text-valign': 'center',
            'text-halign': 'center',
            'font-size': 9,
            'background-color': '#6366f1',
            width: 36,
            height: 36,
          },
        },
        {
          selector: 'node[kind = "device"]',
          style: {'background-color': '#4f46e5', width: 44, height: 44},
        },
        {
          selector: 'node[kind = "application"]',
          style: {'background-color': '#7c3aed'},
        },
        {
          selector: 'node[kind = "surface_group"]',
          style: {'background-color': '#0d9488', shape: 'round-rectangle'},
        },
        {
          selector: 'node[kind = "surface"]',
          style: {'background-color': '#0891b2', width: 28, height: 28},
        },
        {
          selector: 'edge',
          style: {
            width: 1.5,
            'line-color': '#94a3b8',
            'target-arrow-color': '#94a3b8',
            'target-arrow-shape': 'triangle',
            'curve-style': 'bezier',
            label: 'data(label)',
            'font-size': 8,
            'text-opacity': hideEdgeLabels ? 0 : 0,
          },
        },
        {
          selector: ':selected',
          style: {'border-width': 3, 'border-color': '#fbbf24'},
        },
        {
          selector: 'edge:selected',
          style: {'text-opacity': 1, 'line-color': '#f59e0b'},
        },
      ],
      layout: {name: 'preset'},
      minZoom: 0.15,
      maxZoom: 3,
      wheelSensitivity: 0.2,
    });
    _bindCyEvents();
    _runLayout();
    _cy.fit(undefined, 40);
  }

  function _shotUrl(path) {
    return `/api/data/file?path=${encodeURIComponent(String(path || ''))}`;
  }

  async function _loadScreenshots(surfaceId) {
    const qs = new URLSearchParams({surface_id: surfaceId});
    return fetch(`/api/resource-graph/surface-screenshots?${qs}`).then((r) => r.json());
  }

  function _surfacesForNode(nodeId) {
    if (Array.isArray(_graph?.surfaces) && _graph.surfaces.length) {
      return _graph.surfaces.filter((s) => s.belongs_to_node_id === nodeId);
    }
    const count = Number((_graph?.surface_groups || {})[nodeId] || 0);
    if (!count) return [];
    return [{
      surface_id: '',
      surface_kind: _wbCopy('surfaces', 'Surfaces', 'Поверхности'),
      screenshot_count: 0,
      _grouped: true,
      _count: count,
    }];
  }

  function _transitionListHtml(rows, emptyLabel) {
    if (!rows.length) {
      return `<div class="mgr-meta">${esc(emptyLabel)}</div>`;
    }
    return rows.slice(0, 12).map((tr) => (
      `<div class="resource-graph-edge-line">${esc(tr.trigger || 'transition')}</div>`
    )).join('');
  }

  async function _renderDetail(target) {
    const panel = _detail();
    if (!panel) return;
    panel.hidden = false;
    _syncInspectorSheet();
    if (_useTouchInspector()) {
      panel.classList.add('rg-inspector--half');
      panel.classList.remove('rg-inspector--full');
    }

    if (target.kind === 'node') {
      const node = (_graph?.nodes || []).find((n) => n.node_id === target.id);
      if (!node) return;
      const surfaces = _surfacesForNode(node.node_id);
      const canExpand = Boolean(
        surfaces[0]?._grouped
        || (Number((_graph?.surface_groups || {})[node.node_id] || 0) > 0 && !_graph?.surfaces?.length),
      );
      panel.innerHTML = `<div class="mgr-title">${esc(node.label || node.node_id)}</div>
        <div class="mgr-meta">${esc(node.node_kind || '')} · ${esc(node.lifecycle_state || node.status || '')}</div>
        ${canExpand ? `<button type="button" class="btn" id="resourceGraphExpandNode">${esc(_wbCopy('expand', 'Expand node', 'Развернуть узел'))}</button>` : ''}
        <details class="rg-tech-details"><summary>${esc(_wbCopy('tech', 'Technical details', 'Технические детали'))}</summary><code>${esc(node.node_id)}</code></details>
        ${surfaces.map((s) => {
          if (s._grouped) {
            return `<div class="mgr-meta">${Number(s._count || 0)} ${_wbCopy('surfaces', 'Surfaces', 'Поверхности')}</div>`;
          }
          return `<button type="button" class="resource-graph-node" data-surface-id="${esc(s.surface_id)}" style="margin-top:6px">
            <div>${esc(s.surface_kind || 'surface')}</div>
            <div class="resource-graph-node-kind">${esc(_wbCopy('screenshots', 'Screenshots', 'Скриншоты'))}: ${Number(s.screenshot_count || 0)}</div>
          </button>`;
        }).join('') || `<div class="mgr-empty">${esc(_wbCopy('surfaces', 'Surfaces', 'Поверхности'))}: —</div>`}`;
      panel.querySelector('#resourceGraphExpandNode')?.addEventListener('click', () => expandNode(node.node_id));
      panel.querySelectorAll('[data-surface-id]').forEach((btn) => {
        const sid = btn.getAttribute('data-surface-id');
        if (sid) btn.addEventListener('click', () => selectSurface(sid));
      });
      _wireInspectorChrome(panel);
      return;
    }

    if (target.kind === 'surface') {
      const surface = (_graph?.surfaces || []).find((s) => s.surface_id === target.id);
      const {incoming, outgoing} = _transitionsForSurface(target.id);
      panel.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span></div>`;
      const shots = await _loadScreenshots(target.id);
      const diag = shots.screenshot_diagnostics || _graph?.screenshot_diagnostics || {};
      const gallery = (shots.screenshots || []).map((shot) => (
        shot.exists
          ? `<img class="resource-graph-shot" src="${esc(_shotUrl(shot.path))}" alt="" loading="lazy">`
          : `<div class="resource-graph-shot missing" title="${esc(shot.path)}">missing</div>`
      )).join('');
      panel.innerHTML = `<div class="mgr-title">${esc(surface?.surface_kind || 'surface')}</div>
        <div class="mgr-meta">${esc(surface?.last_visual_verdict || '')}</div>
        <details class="rg-tech-details"><summary>${esc(_wbCopy('tech', 'Technical details', 'Технические детали'))}</summary><code>${esc(target.id)}</code></details>
        ${diag.owner_hint && !gallery ? `<div class="mgr-meta">${esc(diag.owner_hint)}</div>` : ''}
        <div class="resource-graph-shots rg-shot-strip">${gallery || `<div class="mgr-empty">${esc(_wbCopy('no_shots', 'No screenshots', 'Нет скриншотов'))}</div>`}</div>
        <div class="resource-graph-edges" style="margin-top:8px">
          <div class="resource-graph-col-title">in</div>
          ${_transitionListHtml(incoming, _wbCopy('no_transitions', 'No transitions', 'Нет переходов'))}
          <div class="resource-graph-col-title" style="margin-top:6px">out</div>
          ${_transitionListHtml(outgoing, _wbCopy('no_transitions', 'No transitions', 'Нет переходов'))}
        </div>`;
      _wireInspectorChrome(panel);
    }
  }

  function _wireInspectorChrome(panel) {
    const chrome = `<div class="rg-inspector-chrome">
      <button type="button" class="btn rg-btn" id="resourceGraphInspectorHalf" aria-label="Half height">½</button>
      <button type="button" class="btn rg-btn" id="resourceGraphInspectorFull" aria-label="Full height">⤢</button>
      <button type="button" class="btn rg-btn" id="resourceGraphCloseInspector">${esc(_wbCopy('close', 'Close', 'Закрыть'))}</button>
    </div>`;
    panel.insertAdjacentHTML('beforeend', chrome);
    panel.querySelector('#resourceGraphCloseInspector')?.addEventListener('click', _closeInspector);
    panel.querySelector('#resourceGraphInspectorHalf')?.addEventListener('click', () => {
      _inspectorSnap = 'half';
      panel.classList.add('rg-inspector--half');
      panel.classList.remove('rg-inspector--full');
    });
    panel.querySelector('#resourceGraphInspectorFull')?.addEventListener('click', () => {
      _inspectorSnap = 'full';
      panel.classList.remove('rg-inspector--half');
      panel.classList.add('rg-inspector--full');
    });
  }

  function _transitionsForSurface(surfaceId) {
    const transitions = Array.isArray(_graph?.transitions) ? _graph.transitions : [];
    return {
      incoming: transitions.filter((tr) => tr.to_surface_id === surfaceId),
      outgoing: transitions.filter((tr) => tr.from_surface_id === surfaceId),
    };
  }

  function selectNode(nodeId) {
    _selected = {kind: 'node', id: nodeId};
    _focusNodeId = nodeId;
    _renderDetail(_selected);
    if (_cy) {
      _cy.$(':selected').unselect();
      const n = _cy.getElementById(nodeId);
      if (n.nonempty()) n.select();
    }
  }

  async function expandNode(nodeId) {
    _focusNodeId = nodeId;
    _renderMode = 'expanded-node';
    const profile = typeof _currentUiProfile !== 'undefined' ? _currentUiProfile : 'desktop';
    const qs = new URLSearchParams({mode: 'node_detail', node_id: nodeId, profile});
    try {
      _graph = await fetch(`/api/resource-graph/graph?${qs}`).then((r) => r.json());
      renderGraph();
      selectNode(nodeId);
    } catch (_e) {
      renderGraph();
    }
  }

  function selectSurface(surfaceId) {
    if (!surfaceId || surfaceId.includes('(group)')) return;
    _selected = {kind: 'surface', id: surfaceId};
    _focusSurfaceId = surfaceId;
    _renderMode = 'transition-focus';
    renderGraph();
    _renderDetail(_selected);
    if (_cy) {
      _cy.$(':selected').unselect();
      const n = _cy.getElementById(`${SURFACE_PREFIX}${surfaceId}`);
      if (n.nonempty()) n.select();
    }
  }

  function graphUrl() {
    const profile = typeof _currentUiProfile !== 'undefined' ? _currentUiProfile : 'desktop';
    const mode = (profile === 'mobile' || profile === 'satellite') ? 'overview' : 'full';
    return `/api/resource-graph/graph?${new URLSearchParams({mode, profile})}`;
  }

  function ensureShell() {
    const main = _main();
    if (!main || document.getElementById('resourceGraphWorkbench')) return;
    main.innerHTML = `<div class="rg-workbench" id="resourceGraphWorkbench">
      <div class="rg-toolbar" id="resourceGraphToolbar"></div>
      <div id="resourceGraphFilterSheet" class="rg-filter-sheet" hidden></div>
      <div class="rg-canvas-wrap">
        <div id="resourceGraphCy"></div>
        <div id="resourceGraphFallback" class="rg-fallback-list" hidden></div>
      </div>
    </div>`;
    _renderToolbar();
  }

  async function load(url) {
    // Guard against re-entrancy: workspaceMgr.open('resource-graph') calls
    // resourceGraphMgr.load() which calls this load(); calling workspaceMgr.open
    // again here would recurse and pile up overlapping fetches that each hold a
    // tunnel timeout (freezing the satellite WebView). The flag also prevents a
    // new fetch while one is already in-flight when swiping across tabs.
    if (_loading) return;
    _loading = true;
    if (typeof workspaceMgr !== 'undefined' && workspaceMgr.open) {
      workspaceMgr.open('resource-graph', {refresh: true});
    }
    ensureShell();
    const cyEl = document.getElementById('resourceGraphCy');
    if (cyEl) {
      cyEl.innerHTML = '<div class="mgr-loading" style="padding:24px"><span class="mgr-spinner"></span></div>';
    }
    const sheet = document.getElementById('resourceGraphFilterSheet');
    if (sheet) sheet.hidden = true;
    _closeInspector();
    _focusNodeId = null;
    _focusSurfaceId = null;
    _renderMode = 'overview';
    try {
      _graph = await fetch(url || graphUrl()).then((r) => r.json());
      _renderMode = String(_graph?.mode || 'overview');
      _selected = null;
      _renderToolbar();
      renderGraph();
    } catch (e) {
      _destroyCy();
      if (cyEl) {
        cyEl.innerHTML = `<div class="mgr-empty">${esc(e.message || 'load failed')}</div>`;
      }
    } finally {
      _loading = false;
    }
  }

  function init() {
    ensureShell();
    _renderToolbar();
  }

  return {
    init,
    load,
    graphUrl,
    renderGraph,
    selectNode,
    selectSurface,
    expandNode,
    toCytoscapeElements,
  };
})();

window.resourceGraphWorkbench = resourceGraphWorkbench;
