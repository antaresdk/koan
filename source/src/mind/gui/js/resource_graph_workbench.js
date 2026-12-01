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
  let _graphMode = 'resources';
  let _visibleResourceElements = [];
  let _graphModeChosen = false;
  let _temporaryGraphId = null;
  let _temporaryCanvasView = null;
  const _temporaryArchive = new Map();
  const _historyPages = new Map();
  const MAX_HISTORY_GRAPHS = 100;
  const MAX_HISTORY_ITEMS = 2000;
  let _historyLimitReached = false;
  let _editsRevision = null;
  let _historyGeneration = 0;
  let _deleteBusy = false;
  let _deleteError = '';
  let _cy = null;
  let _thumbnailAbort = null;
  let _loading = false;
  let _loadingWaiters = [];
  let _pollTimer = null;
  let _toolbarSizeObserver = null;
  let _selected = null;
  let _contentRequest = 0;
  let _contentOffset = 0;
  let _contentApp = '';
  let _contentParent = '';
  let _search = '';
  let _layoutName = 'breadthfirst';
  let _segment = 'all';
  let _listView = false;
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

  function _formatCopy(key, en, ru, values) {
    return _wbCopy(key, en, ru).replace(/\{(\w+)\}/g, (_, name) => String(values[name] ?? ''));
  }

  function _shownCount(shown, total) {
    return _formatCopy('shown_count', 'Shown {shown} of {total}', 'Показано {shown} из {total}', {shown, total});
  }

  function _searchScope() {
    const loaded = (_graph?.surfaces || []).length;
    const total = Number(_graph?.summary?.surfaces ?? loaded);
    return _search.trim() && loaded < total
      ? _formatCopy('search_scope', 'Searching loaded windows: {loaded} of {total}', 'Поиск по загруженным {loaded} из {total}', {loaded, total}) : '';
  }

  function _reasonText(code) {
    const labels = {
      candidate_not_accepted: ['Candidate has not been accepted into the main graph', 'Кандидат ещё не принят в основной граф'],
      exact_observation_duplicate: ['The exact observation was already counted', 'Это же наблюдение уже учтено'],
      expired_support: ['Supporting observations have expired', 'Срок подтверждающих наблюдений истёк'],
      first_distinct_structural_observation: ['First distinct window structure', 'Первое отдельное наблюдение структуры окна'],
      ambiguous_structure_targets: ['Several windows have matching structure', 'Структура подходит к нескольким окнам'],
      structure_evidence_unavailable: ['Window structure evidence is unavailable', 'Свидетельства структуры окна недоступны'],
      native_bound_frame: ['Frame is bound to the native window observation', 'Кадр связан с наблюдением окна ОС'],
      non_atomic_mark_frame: ['Window mark and frame were not captured together', 'Метка окна и кадр получены не одновременно'],
      single_recording: ['Seen in one recording', 'Видно в одной записи'],
      incomplete_tree: ['Window structure is incomplete', 'Дерево окна неполное'],
      through_unobserved: ['Through an unseen window', 'Через невиданное окно'],
      trigger_not_repeatable: ['Action is not repeatable', 'Действие не повторимо'],
      single_observation: ['Seen once', 'Виден один раз'],
      node_not_ready: ['Window is not ready', 'Окно не готово'],
      not_ready: ['Window is not ready for comparison', 'Окно ещё не готово к сравнению'],
      no_recognition: ['Window has not been recognized yet', 'Экран ещё не распознан'],
      recognition_uncertain: ['Window recognition is uncertain', 'Распознавание экрана неуверенное'],
      model_unavailable: ['Model was unavailable', 'Модель была недоступна'],
      insufficient_evidence: ['Not enough evidence for comparison', 'Недостаточно данных для сравнения'],
      identity_or_controls_unresolved: ['Window identity or key controls are unconfirmed', 'Идентичность окна или ключевые кнопки не подтверждены'],
      difference_unresolved: ['Window differences are unexplained', 'Различия окон не объяснены'],
      unsupported_merge_evidence: ['This observation cannot confirm a window match', 'По этому наблюдению нельзя подтвердить совпадение окон'],
      merge_scope_mismatch: ['Window program, device or type differs', 'Программа, устройство или тип окна отличаются'],
      missing_owner_provenance: ['Window origin is unconfirmed', 'Происхождение окна не подтверждено'],
      merge_owner_mismatch: ['Window identity differs', 'Идентичность окна отличается'],
      unconfirmed_owner_continuity: ['Window continuity between observations is unconfirmed', 'Непрерывность окна между наблюдениями не подтверждена'],
      merge_owner_lifetime_mismatch: ['Observations belong to different application runs', 'Наблюдения относятся к разным запускам программы'],
      missing_device_provenance: ['Device identity is unconfirmed', 'Идентичность устройства не подтверждена'],
      native_uia_conflict: ['Window controls differ', 'Элементы управления окна отличаются'],
      merge_confirmation_missing: ['Window match lacks structural or image confirmation', 'Совпадение окон не подтверждено структурой или изображением'],
      merge_evidence_unavailable: ['Evidence for window comparison is unavailable', 'Данные для сравнения окон недоступны'],
      ambiguous_same: ['Several known windows match', 'Подходит несколько известных окон'],
      stable_structure_and_role: ['Matches one known window', 'Совпал с одним известным экраном'],
      unseen: ['No similar windows in the graph', 'Похожих экранов в графе не было'],
      structural_conflict: ['Window structure differs', 'Структура окна отличается'],
      same_key_conflict: ['Window with the same key looks different', 'Окно с тем же ключом выглядит иначе'],
      no_match: ['No similar window matched', 'Не совпал ни с одним похожим экраном'],
      critical_control_conflict: ['Key controls differ', 'Ключевые кнопки отличаются'],
      role_conflict: ['Window purpose differs', 'Назначение окна отличается'],
      unsupported_variant: ['This window variant cannot be compared', 'Этот вариант экрана не сравнивается'],
      invalid_comparison: ['Comparison response failed validation', 'Ответ о сравнении не прошёл проверку'],
      verdict_outside_list: ['Verdict referenced an unoffered window', 'Вердикт указал окно вне списка сравнения'],
      koan_window: ['This is a Koan window', 'Это окно самого Koan'],
      unsupported_surface: ['This window type is unsupported', 'Этот тип экрана не поддерживается'],
      repeat: ['Same key, structure and image', 'Тот же ключ, структура и картинка'],
    };
    const label = labels[code];
    return label ? _wbCopy(`defer_${code}`, ...label) : _wbCopy('defer_unknown', 'Reason is unavailable', 'Причина недоступна');
  }

  function _verdictText(verdict) {
    if (!verdict || typeof verdict !== 'object') return _wbCopy('awaiting_verdict', 'Awaiting verdict', 'Ждёт вердикта');
    const known = ['new', 'same', 'changed', 'skip', 'defer', 'repeat'].includes(verdict.verdict);
    const statusCode = !known ? 'awaiting_verdict' : verdict.verdict === 'defer' ? 'deferred' : verdict.status;
    const status = statusCode === 'ready'
      ? _wbCopy('ready', 'Ready', 'Готово')
      : statusCode === 'deferred'
        ? _wbCopy('deferred', 'Deferred', 'Отложено')
        : _wbCopy('awaiting_verdict', 'Awaiting verdict', 'Ждёт вердикта');
    const labels = {new: ['New window', 'Новый экран'], same: ['Known window', 'Известный экран'],
      changed: ['Window changed', 'Экран изменился'], skip: ['Not added', 'Не внесено'],
      repeat: ['Repeat observation', 'Повторное наблюдение']};
    const label = labels[verdict.verdict];
    const reasons = [...new Set([verdict.reason, ...(verdict.defer_reasons || [])].filter(Boolean))].map(_reasonText);
    return [label ? _wbCopy(`verdict_${verdict.verdict}`, ...label) : '', status, reasons.join(', ')].filter(Boolean).join(' · ');
  }

  function _stateText(state) {
    const labels = {active: ['Active', 'Активно'], stale: ['Stale', 'Устарело'],
      changed: ['Changed', 'Изменилось'],
      archived: ['Archived', 'В архиве'], stable: ['Stable', 'Стабильно'],
      candidate: ['Candidate', 'Кандидат'], dormant: ['Dormant', 'Неактивно']};
    return labels[state] ? _wbCopy(`state_${state}`, ...labels[state]) : _wbCopy('unknown', 'Unknown', 'Неизвестно');
  }

  function _surfaceType(kind) {
    const labels = {app_main: ['Application window', 'Окно программы'], dialog: ['Dialog', 'Диалог'],
      launcher: ['Launcher', 'Панель запуска'], lock: ['Lock screen', 'Экран блокировки']};
    return labels[kind] ? _wbCopy(`type_${kind}`, ...labels[kind]) : _wbCopy('window', 'Window', 'Окно');
  }

  function _nodeLabel(node, fallback = node.node_id) {
    const label = String(node.label || '').trim();
    if (node.label_code === 'no_program') return _wbCopy('no_program', 'No application', 'Без программы');
    if (node.node_kind === 'device') {
      const id = String(node.node_id || '');
      const binding = String(node.device_ref || '').trim();
      // The read-model uses the device binding as a label when no name exists.
      if (!label || label === binding || label === id || label === 'device' ||
          (id.startsWith('device:') && label === id.slice('device:'.length))) {
        return _wbCopy('device', 'Device', 'Устройство');
      }
    }
    return label || fallback || '';
  }

  function _nodeMatchesSearch(node) {
    return _matchesSearch(`${_nodeLabel(node)} ${node.label || ''} ${node.node_id || ''} ${node.node_kind || ''}`);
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

    const surfaceMatches = surface => _surfacePassesFilters(surface) &&
      _matchesSearch(`${surface.label || surface.title || surface.surface_kind} ${surface.surface_id}`);
    const surfaceRow = surface => {
      const gate = (graph.gates || []).filter(row => row.to_surface_id === surface.surface_id &&
        ['confirmed', 'presumed', 'broken'].includes(row.state))
        .sort((a, b) => String(a.gate_id || a.gate).localeCompare(String(b.gate_id || b.gate)))[0];
      return {id: `${SURFACE_PREFIX}${surface.surface_id}`,
        label: String(surface.label || surface.title || surface.surface_kind || _wbCopy('surface', 'Surface', 'Поверхность')).slice(0, 48),
        kind: 'surface', type: 'surface', parent: surface.belongs_to_node_id,
        gate: gate?.state || '', shots: Number(surface.screenshot_count || 0)};
    };
    const addTransitions = () => {
      const byId = new Map(surfaces.map(surface => [surface.surface_id, surface]));
      const emitted = new Set();
      transitions.slice().sort((a, b) => `${a.from_surface_id}:${a.to_surface_id}:${a.trigger || ''}`
        .localeCompare(`${b.from_surface_id}:${b.to_surface_id}:${b.trigger || ''}`)).forEach(tr => {
        const id = `tr:${tr.from_surface_id}->${tr.to_surface_id}`;
        if (emitted.has(id)) return;
        if (addEdge({id, source: `${SURFACE_PREFIX}${tr.from_surface_id}`,
          target: `${SURFACE_PREFIX}${tr.to_surface_id}`, label: tr.trigger || '', type: 'transition',
          cross: byId.get(tr.from_surface_id)?.belongs_to_node_id !== byId.get(tr.to_surface_id)?.belongs_to_node_id ? 1 : 0})) emitted.add(id);
      });
    };

    // Full general-graph projections contain real surfaces. Keep resource
    // context and count every node and edge against the existing shared cap.
    if (graph?.graph === 'general' && mode === 'overview' && surfaces.length &&
        (surfaces.length <= maxElements || _search)) {
      const sorted = nodes.filter(_nodePassesFilters).slice().sort((a, b) =>
        Number(b.node_kind === 'device') - Number(a.node_kind === 'device') ||
        String(a.node_id).localeCompare(String(b.node_id)));
      const visibleSurfaces = surfaces.filter(surfaceMatches);
      sorted.forEach(node => {
        if (!_nodeMatchesSearch(node) &&
            !visibleSurfaces.some(surface => surface.belongs_to_node_id === node.node_id)) return;
        addNode({id: node.node_id, label: _nodeLabel(node, node.node_kind).slice(0, 48),
          kind: node.node_kind, type: 'resource'});
      });
      edges.slice().sort((a, b) => `${a.source_node_id}:${a.target_node_id}:${a.edge_kind}`.localeCompare(`${b.source_node_id}:${b.target_node_id}:${b.edge_kind}`))
        .forEach(edge => addEdge({id: `${edge.source_node_id}->${edge.target_node_id}:${edge.edge_kind}`,
        source: edge.source_node_id, target: edge.target_node_id, label: '', type: 'edge'}));
      if (_segment === 'all' || _segment === 'surfaces') {
        visibleSurfaces.slice().sort((a, b) => String(a.surface_id).localeCompare(String(b.surface_id)))
          .forEach(surface => {
            if (!nodeIds.has(surface.belongs_to_node_id)) return;
            addNode(surfaceRow(surface));
          });
        addTransitions();
      }
      return elements;
    }

    if (mode === 'transition-focus' && focusSurfaceId) {
      const surface = surfaces.find((s) => s.surface_id === focusSurfaceId);
      const label = surface?.label || surface?.title || surface?.surface_kind || 'surface';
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

    if (mode === 'expanded-node') {
      const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
      const signature = (node) => JSON.stringify([node.node_id, node.parent_node_id,
        node.node_kind, node.label, node.screenshot_count, node.lifecycle_state, node.status]);
      const byId = new Map();
      nodes.slice().sort((a, b) => compare(signature(a), signature(b))).forEach((node) => {
        if (!byId.has(node.node_id)) byId.set(node.node_id, node);
      });
      if (!byId.has(focusNodeId)) return elements;
      const orderedIds = [focusNodeId];
      const seen = new Set(orderedIds);
      let parent = byId.get(focusNodeId).parent_node_id;
      while (parent && byId.has(parent) && !seen.has(parent)) {
        orderedIds.push(parent);
        seen.add(parent);
        parent = byId.get(parent).parent_node_id;
      }
      [...byId.values()].filter((node) => node.parent_node_id === focusNodeId && !seen.has(node.node_id))
        .sort((a, b) => compare(a.node_id, b.node_id)).forEach((node) => orderedIds.push(node.node_id));
      const matchingSurfaces = surfaces.filter(surface => surface.belongs_to_node_id === focusNodeId && surfaceMatches(surface));
      const eligible = orderedIds.map((id) => byId.get(id)).filter((node) =>
        _nodePassesFilters(node) && (_nodeMatchesSearch(node) ||
          (node.node_id === focusNodeId && matchingSurfaces.length > 0)));
      const eligibleIds = new Set(eligible.map((node) => node.node_id));
      const edgeId = (edge) => `${edge.source_node_id}->${edge.target_node_id}:${edge.edge_kind || 'edge'}`;
      const rankedEdges = edges.filter((edge) => eligibleIds.has(edge.source_node_id) &&
        eligibleIds.has(edge.target_node_id) && _matchesSearch(edgeId(edge))).slice().sort((a, b) =>
        Number(b.edge_kind === 'hosts') - Number(a.edge_kind === 'hosts') || compare(edgeId(a), edgeId(b)));
      const addedEdges = new Set();
      const emitEdge = (edge) => {
        const id = edgeId(edge);
        if (!addedEdges.has(id) && addEdge({id, source: edge.source_node_id,
          target: edge.target_node_id, label: edge.edge_kind || '', type: 'edge'})) addedEdges.add(id);
      };
      const resourceRows = [];
      eligible.forEach((node) => {
        const connection = rankedEdges.find((edge) =>
          (edge.source_node_id === node.node_id && nodeIds.has(edge.target_node_id)) ||
          (edge.target_node_id === node.node_id && nodeIds.has(edge.source_node_id)));
        if (budget < (connection ? 2 : 1)) return;
        const row = {id: node.node_id, label: _nodeLabel(node).slice(0, 48),
          kind: node.node_kind || 'node', type: 'resource'};
        addNode(row);
        resourceRows.push(row);
        if (connection) emitEdge(connection);
      });
      rankedEdges.forEach(emitEdge);
      // Compound parents must exist in this render and must not form a cycle.
      resourceRows.forEach((row) => {
        const parentId = byId.get(row.id).parent_node_id;
        if (!nodeIds.has(parentId)) return;
        const chain = new Set([row.id]);
        let current = parentId;
        while (nodeIds.has(current)) {
          if (chain.has(current)) return;
          chain.add(current);
          current = byId.get(current)?.parent_node_id;
        }
        row.parent = parentId;
      });
      matchingSurfaces
        .slice().sort((a, b) => compare(a.surface_id, b.surface_id) ||
          compare(String(a.surface_kind || ''), String(b.surface_kind || ''))).forEach((surface) => {
          const sid = `${SURFACE_PREFIX}${surface.surface_id}`;
          if (nodeIds.has(focusNodeId) && !nodeIds.has(sid)) addNode(surfaceRow(surface));
        });
      addTransitions();
      return elements;
    }

    // Reserve a connecting edge together with each node before spending on
    // optional surface groups. The cap counts both nodes and edges.
    const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
    const eligible = nodes.filter((node) => _nodePassesFilters(node) &&
      _nodeMatchesSearch(node));
    const eligibleIds = new Set(eligible.map((node) => node.node_id));
    const deviceIds = new Set(eligible.filter((node) => node.node_kind === 'device').map((node) => node.node_id));
    const edgeId = (edge) => `${edge.source_node_id}->${edge.target_node_id}:${edge.edge_kind || 'edge'}`;
    const rankedEdges = edges.filter((edge) => eligibleIds.has(edge.source_node_id) &&
      eligibleIds.has(edge.target_node_id) && _matchesSearch(edgeId(edge))).slice().sort((a, b) =>
      Number(b.edge_kind === 'hosts') - Number(a.edge_kind === 'hosts') || compare(edgeId(a), edgeId(b)));
    const hostedIds = new Set(rankedEdges.filter((edge) => edge.edge_kind === 'hosts' &&
      deviceIds.has(edge.source_node_id)).map((edge) => edge.target_node_id));
    const rank = (node) => node.node_kind === 'device' ? 0 :
      node.node_kind === 'application' && (deviceIds.has(node.parent_node_id) || hostedIds.has(node.node_id)) ? 1 : 2;
    const addedEdges = new Set();
    const emitEdge = (edge) => {
      const id = edgeId(edge);
      if (!addedEdges.has(id) && addEdge({id, source: edge.source_node_id,
        target: edge.target_node_id, label: edge.edge_kind || '', type: 'edge'})) addedEdges.add(id);
    };
    eligible.slice().sort((a, b) => rank(a) - rank(b) || compare(a.node_id, b.node_id)).forEach((node) => {
      if (nodeIds.has(node.node_id)) return;
      const connection = rankedEdges.find((edge) =>
        (edge.source_node_id === node.node_id && nodeIds.has(edge.target_node_id)) ||
        (edge.target_node_id === node.node_id && nodeIds.has(edge.source_node_id)));
      if (budget < (connection ? 2 : 1)) return;
      addNode({id: node.node_id, label: _nodeLabel(node).slice(0, 48),
        kind: node.node_kind || 'node', parent: nodeIds.has(node.parent_node_id) ? node.parent_node_id : '', type: 'resource'});
      if (connection) emitEdge(connection);
    });
    rankedEdges.forEach(emitEdge);

    const groupSource = Object.keys(groups).length ? groups : _surfaceGroupsFromNodes(nodes);
    Object.entries(groupSource).sort(([a], [b]) => compare(a, b)).forEach(([parentId, count]) => {
      if (budget <= 0 || !nodeIds.has(parentId)) return;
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
    _temporaryCanvasView = null;
    _thumbnailAbort?.abort();
    _thumbnailAbort = null;
    if (_cy) {
      _cy.destroy();
      _cy = null;
    }
  }

  function _syncInspectorSheet() {
    const panel = _detail();
    if (!panel) return;
    panel.classList.toggle('rg-inspector-sheet', _profile() === 'mobile');
    if (_cy) { _cy.resize(); _cy.fit(undefined, 40); }
    panel.dataset.snap = _useTouchInspector() ? _inspectorSnap : '';
  }

  function _closeInspector() {
    _contentRequest++;
    const panel = _detail();
    if (panel) {
      panel.hidden = true;
      if (_selected?.surface) panel.replaceChildren();
      panel.classList.remove('rg-inspector--half', 'rg-inspector--full', 'rg-content-memory');
    }
    _selected = null;
    _focusSurfaceId = null;
    _renderMode = String(_graph?.mode || 'overview') === 'full' ? 'overview' : (_graph?.mode || 'overview');
    _cy?.$(':selected').unselect();
    if (_cy) { _cy.resize(); _cy.fit(undefined, 40); }
    if (_cy) { _cy.resize(); _cy.fit(undefined, 40); }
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
    const segments = [['all', 'All', 'Всё'], ['device', 'Devices', 'Устройства'],
      ['application', 'Programs', 'Программы'], ['website', 'Sites', 'Сайты'], ['surfaces', 'Surfaces', 'Поверхности']];
    bar.innerHTML = `
      <div class="rg-toolbar-row rg-toolbar-primary">
        <div class="rg-segments rg-graph-modes" role="group" aria-label="${esc(_wbCopy('graph_mode', 'Graph', 'Граф'))}">
          ${[['temporary', 'Temporary graphs', 'Временные графы'], ['resources', 'Resource graph', 'Граф ресурсов']].map(([key,en,ru]) => `<button type="button" class="rg-segment" data-rg-mode="${key}" aria-pressed="${_graphMode === key}">${esc(_wbCopy('graph_mode_' + key,en,ru))}</button>`).join('')}
        </div>
        ${_graphMode === 'temporary' ? `<select id="resourceGraphRecording" class="btn rg-recording-select" aria-label="${esc(_wbCopy('environment', 'Environment', 'Окружение'))}">${_recordingOptions()}</select>
        <button type="button" class="btn rg-btn rg-delete" id="resourceGraphDeleteTemporary"${_deleteBusy || (!_temporaryGraphId && _temporaryGraphs(_graph).length !== 1) ? ' disabled' : ''}>${esc(_wbCopy('delete_temporary_graph','Delete temporary graph','Удалить временный граф'))}</button>` : ''}
        <input type="search" class="rg-search" id="resourceGraphSearch"
          placeholder="${esc(_wbCopy('search', 'Search graph', 'Поиск в графе'))}"
          value="${esc(_search)}" aria-label="${esc(_wbCopy('search', 'Search graph', 'Поиск в графе'))}">
        <div class="rg-segments" role="group" aria-label="${esc(_wbCopy('types', 'Resource types', 'Типы ресурсов'))}">
          ${segments.map(([key,en,ru]) => `<button type="button" class="rg-segment" data-rg-segment="${key}" aria-pressed="${_segment === key}">${esc(_wbCopy('segment_' + key,en,ru))}</button>`).join('')}
        </div>
        <button type="button" class="btn rg-btn" id="resourceGraphFilters">${esc(_wbCopy('filters', 'Filters', 'Фильтры'))}</button>
        <select class="btn rg-btn" id="resourceGraphLayout" aria-label="${esc(_wbCopy('layout', 'Layout', 'Размещение'))}">
          ${[['breadthfirst','Hierarchy','Иерархия'],['cose','Free','Свободно'],['grid','Grid','Сетка']].map(([v,en,ru]) => `<option value="${v}"${_layoutName === v ? ' selected' : ''}>${esc(_wbCopy('layout_' + v,en,ru))}</option>`).join('')}
        </select>
        <button type="button" class="btn rg-btn" id="resourceGraphFit">${esc(_wbCopy('fit', 'Fit', 'Вписать'))}</button>
        <button type="button" class="btn rg-btn" id="resourceGraphReset">${esc(_wbCopy('reset', 'Reset', 'Сброс'))}</button>
        <div class="rg-mobile-zoom" id="resourceGraphMobileZoom" role="group" aria-label="${esc(_wbCopy('zoom','Zoom','Масштаб'))}">
          <button type="button" class="btn rg-btn" id="resourceGraphZoomOut" aria-label="${esc(_wbCopy('zoom_out','Zoom out','Уменьшить'))}">−</button>
          <output id="resourceGraphZoomValue">100%</output>
          <button type="button" class="btn rg-btn" id="resourceGraphZoomIn" aria-label="${esc(_wbCopy('zoom_in','Zoom in','Увеличить'))}">+</button>
        </div>
        <button type="button" class="btn rg-btn" id="resourceGraphList" aria-pressed="${_listView}">${esc(_wbCopy('list','List','Список'))}</button>
        <button type="button" class="btn rg-btn" id="resourceGraphRefresh">${esc(_wbCopy('refresh','Refresh','Обновить'))}</button>
        <button type="button" class="btn rg-btn" id="resourceGraphContentMemory">${esc(_wbCopy('content_memory','Content memory','Память содержимого'))}</button>
      </div>
      <div class="rg-toolbar-row" id="resourceGraphSummaryHost"></div>
      ${_graphMode === 'temporary' ? `<div class="rg-toolbar-row rg-history-controls" aria-live="polite">${_historyControls()}${_deleteBusy ? `<span role="status">${esc(_wbCopy('deleting_temporary','Deleting from temporary graph…','Удаление из временного графа…'))}</span>` : ''}${_deleteError ? `<span class="rg-delete-error" role="alert">${esc(_deleteError)}</span>` : ''}</div>` : ''}`;
    // History/status rows can grow beyond the original two-row desktop toolbar.
    // Keep the shell and inspector below the actual toolbar, including wrapping.
    const syncToolbarHeight = () => {
      const shell = bar.closest?.('.resource-graph-shell');
      const height = bar.getBoundingClientRect?.().height;
      if (shell && Number.isFinite(height) && height > 0) shell.style.setProperty('--rg-toolbar-height', `${height}px`);
    };
    syncToolbarHeight();
    if (typeof ResizeObserver !== 'undefined') {
      _toolbarSizeObserver?.disconnect();
      _toolbarSizeObserver = new ResizeObserver(syncToolbarHeight);
      _toolbarSizeObserver.observe(bar);
    }
    bar.querySelectorAll('[data-rg-history]').forEach(button => button.addEventListener('click', () => _loadOlderHistory(button.dataset.rgHistory)));
    bar.querySelectorAll('[data-rg-mode]').forEach(button => button.addEventListener('click', () => {
      _graphModeChosen = true;
      _graphMode = button.dataset.rgMode;
      _closeInspector();
      _renderToolbar();
      renderGraph();
    }));
    bar.querySelector('#resourceGraphRecording')?.addEventListener('change', event => {
      _temporaryGraphId = event.target.value || null;
      _closeInspector();
      _renderToolbar();
      renderGraph();
    });
    bar.querySelector('#resourceGraphDeleteTemporary')?.addEventListener('click', () => _deleteTemporaryGraph());
    // Resource-kind filters describe the accepted resource graph only.
    if (_graphMode === 'temporary') {
      const search = bar.querySelector('#resourceGraphSearch');
      if (search) search.hidden = true;
      bar.querySelectorAll('[data-rg-segment]').forEach(button => { button.hidden = true; });
      const filterButton = bar.querySelector('#resourceGraphFilters');
      if (filterButton) filterButton.hidden = true;
      const sheet = document.getElementById('resourceGraphFilterSheet');
      if (sheet) sheet.hidden = true;
    }
    bar.querySelectorAll('[data-rg-segment]').forEach(button => button.addEventListener('click', () => {
      _segment = button.dataset.rgSegment;
      _filters.kinds = new Set(['all','surfaces'].includes(_segment) ? DEFAULT_KINDS : [_segment]);
      bar.querySelectorAll('[data-rg-segment]').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
      renderGraph();
    }));
    bar.querySelector('#resourceGraphList')?.addEventListener('click', () => {
      _listView = !_listView;
      bar.querySelector('#resourceGraphList').setAttribute('aria-pressed', String(_listView));
      renderGraph();
    });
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
      _segment = 'all';
      _listView = false;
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
    bar.querySelector('#resourceGraphContentMemory')?.addEventListener('click', () => _showContentMemory(0));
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
    if (_graphMode === 'resources' && _layoutName === 'breadthfirst' && _graph?.graph === 'general' && _cy.nodes('[kind = "surface"]').length) {
      const programs = _cy.nodes('[kind = "application"]');
      const columns = _isBoundedGraphProfile() ? 1 : 2;
      let rowY = 130;
      for (let start = 0; start < programs.length; start += columns) {
        let height = 140;
        programs.slice(start, start + columns).forEach((program, column) => {
          const children = program.children();
          children.forEach((node, i) => node.position({x: 90 + column * 390 + (i % 3) * 116, y: rowY + Math.floor(i / 3) * 92}));
          if (!children.length) program.position({x: 200 + column * 390, y: rowY});
          height = Math.max(height, Math.ceil(children.length / 3) * 92 + 65);
        });
        rowY += height;
      }
      _cy.nodes('[kind = "device"]').forEach((node, i) => node.position({x: 350 + i * 230, y: 25}));
      return;
    }
    const layout = _cy.layout({
      name: _layoutName,
      animate: false,
      directed: true,
      padding: 24,
    });
    layout.run();
  }

  function _renderSummaryCards() {
    if (_graphMode === 'temporary') {
      const visible = _visibleTemporaryGraphs().map(graph => {
        const ids = new Set(_temporaryNodes(graph).map(row => row.node_id));
        return {...graph, nodes:(graph.nodes || []).filter(row => ids.has(row.node_id)),
          observed_states:(graph.observed_states || []).filter(row => ids.has(row.node_id))};
      }).filter(graph => _temporaryNodes(graph).length);
      return `<div class="rg-summary-cards" role="group" aria-label="${esc(_wbCopy('temporary_summary','Temporary graph summary','Сводка временного графа'))}">${[
        [_wbCopy('devices','Devices','Устройства'), new Set(visible.map(row => row.device_ref || row.graph_id)).size],
        [_wbCopy('apps','Apps','Приложения'), new Set(visible.flatMap(graph => (graph.nodes || []).map(row => `${graph.device_ref || graph.graph_id}:${row.application_id || row.program || row.node_id}`))).size],
        [_wbCopy('windows','Windows','Окна'), visible.reduce((sum,row) => sum + (row.nodes?.length || 0),0)],
        [_wbCopy('observed_states','Observed states','Наблюдаемые состояния'), new Set(visible.flatMap(row => (row.observed_states || []).map(state => state.node_id))).size],
        [_wbCopy('transitions','Transitions','Переходы'), visible.reduce((sum,row) => sum + _temporaryEdges(row).length,0)],
      ].map(([label,count]) => `<div class="rg-summary-card"><span>${esc(label)}</span><b>${count}</b></div>`).join('')}</div>`;
    }
    const summary = _graph?.summary || {};
    const diag = _graph?.screenshot_diagnostics || {};
    return `<div class="rg-summary-cards" role="group" aria-label="${esc(_wbCopy('recognized_summary','Recognized resource summary','Сводка распознанных ресурсов'))}">
      <span class="mgr-meta">${esc(_wbCopy('recognized_resources','Recognized resources','Распознанные ресурсы'))}</span>
      <div class="rg-summary-card"><span>${esc(_wbCopy('devices', 'Devices', 'Устройства'))}</span><b>${Number(summary.devices || 0)}</b></div>
      <div class="rg-summary-card"><span>${esc(_wbCopy('apps', 'Apps', 'Приложения'))}</span><b>${Number(summary.applications || 0)}</b></div>
      <div class="rg-summary-card"><span>${esc(_wbCopy('surfaces', 'Surfaces', 'Поверхности'))}</span><b>${Number(summary.surfaces || 0)}</b></div>
      <div class="rg-summary-card"><span>${esc(_wbCopy('transitions', 'Transitions', 'Переходы'))}</span><b>${Number(summary.transitions || 0)}</b></div>
      <div class="rg-summary-card"><span>${esc(_wbCopy('screenshots', 'Screenshots', 'Скриншоты'))}</span><b>${Number(summary.screenshot_surfaces || 0)}</b></div>
      ${diag.surfaces_without_paths ? `<div class="rg-summary-card"><span>${esc(_wbCopy('no_shots', 'No screenshots', 'Нет скриншотов'))}</span><b>${Number(diag.surfaces_without_paths || 0)}</b></div>` : ''}
    </div>${_renderUnionSummary()}`;
  }

  function _renderUnionSummary() {
    const rows = (_graph?.unions || []).filter(row => row.kind === 'application');
    if (!rows.length) return '';
    const count = value => Number.isSafeInteger(value) && value >= 0 ? value : 0;
    return `<section class="rg-unions" aria-label="${esc(_wbCopy('union_summary', 'Application unions', 'Объединения приложений'))}">
      ${rows.map(row => `<p>${esc(_wbCopy('union_application', 'Application', 'Приложение'))}: ${count(row.device_count)} ${esc(_wbCopy('union_devices', 'devices', 'устройств'))}, ${count(row.account_count)} ${esc(_wbCopy('union_accounts', 'accounts', 'аккаунтов'))}</p>`).join('')}
    </section>`;
  }

  // Up to two temporary-graph nodes chosen for a side-by-side look: [{device, node, label}].
  let _candidateCompare = [];

  function _candidatePictureUrl(device, node) {
    return `/api/resource-graph/candidate-picture?${new URLSearchParams({device, node})}`;
  }

  function candidateCompareHtml() {
    const hint = _wbCopy('candidate_compare_hint', 'Tick two nodes that have a picture to see them side by side.', 'Отметьте два узла с картинкой, чтобы увидеть их рядом.');
    const title = _wbCopy('candidate_compare', 'Picture comparison', 'Сравнение картинок');
    if (!_candidateCompare.length) return `<div class="rg-candidate-compare"><b>${esc(title)}</b><p>${esc(hint)}</p></div>`;
    return `<div class="rg-candidate-compare"><b>${esc(title)}</b>
      <button type="button" data-candidate-clear>${esc(_wbCopy('candidate_compare_clear', 'Clear', 'Сбросить'))}</button>
      ${_candidateCompare.length < 2 ? `<p>${esc(hint)}</p>` : ''}
      <div class="rg-candidate-compare-pair">${_candidateCompare.map(item => `<figure>
        <img alt="${esc(item.label)}" src="${esc(_candidatePictureUrl(item.device, item.node))}">
        <figcaption>${esc(item.label)}<br><small>${esc(item.device)}</small></figcaption></figure>`).join('')}</div></div>`;
  }

  function _candidateChosen(device, node) {
    return _candidateCompare.some(item => item.device === device && item.node === node);
  }

  function candidateNodeHtml(device, row, reasons) {
    const label = row.label || row.node_id;
    const picture = row.picture
      ? `<img loading="lazy" alt="${esc(label)}" src="${esc(_candidatePictureUrl(device, row.node_id))}">`
      : `<div class="rg-candidate-nopicture">${esc(_wbCopy('candidate_no_picture', 'No picture saved', 'Картинка не сохранена'))}</div>`;
    const box = row.picture
      ? `<input type="checkbox" data-candidate-device="${esc(device)}" data-candidate-node="${esc(row.node_id)}" data-candidate-label="${esc(label)}"${_candidateChosen(device, row.node_id) ? ' checked' : ''}>`
      : '';
    return `<li class="rg-candidate-node">${picture}<label>${box}<span>${esc(label)}<small>${esc(reasons(row))}</small></span></label></li>`;
  }

  function candidateHtml(graph) {
    const candidates = graph?.candidates;
    if (!candidates) return '';
    const build = candidates.build || {};
    const count = key => build[key] == null ? '—' : Number(build[key]);
    const reasons = row => (row.defer_reasons || ['candidate_not_accepted']).map(_reasonText).join(' · ');
    const devices = (candidates.devices || []).slice(0, 80);
    let remaining = 80, transitionsLeft = 50;
    return `<section class="rg-candidates" aria-label="${esc(_wbCopy('candidates', 'Temporary recording graphs', 'Временные графы записей'))}">
      <h3>${esc(_wbCopy('test_graph', 'Test graph', 'Тестовый граф'))}</h3>
      <p>${esc(_wbCopy('candidate_separation', 'Accepted graph is shown on the main canvas. Recording candidates below cannot execute actions.', 'Принятое показано на основном холсте. Кандидаты записей ниже не исполняют действия.'))}</p>
      <p role="status">${esc(_wbCopy('build_saved', 'Latest saved build observation', 'Последнее сохранённое состояние сборки'))}${build.observed_at ? ` · ${esc(new Date(build.observed_at * 1000).toLocaleString())}` : ''}:
      ${esc(_wbCopy('build_processed', 'Processed', 'Обработано'))}: ${count('processed')} ·
      ${esc(_wbCopy('build_pending', 'Pending', 'Ждёт'))}: ${count('pending')} ·
      ${esc(_wbCopy('build_foreign', 'Skipped as foreign', 'Пропущено как чужое'))}: ${count('skipped_foreign')} ·
      ${esc(_wbCopy('build_failed', 'Errors', 'Ошибка'))}: ${count('failed')}
      ${build.complete ? '' : ` · ${esc(_wbCopy('build_partial', 'Partial coverage', 'Неполный обзор'))}`}
      · ${esc(_wbCopy('build_raw_scope', 'Counts cover saved source scan; retained-only sources may be outside this scan.', 'Счётчики относятся к сохранённому обзору источников; записи только в сохранённых свидетельствах могут быть вне обзора.'))}</p>
      ${candidateCompareHtml()}
      ${devices.map(device => {
        if (remaining < 2) return '';
        const nodes = (device.nodes || []).slice(0, remaining - 1);
        remaining -= nodes.length + 1;
        const ids = new Set(nodes.map(row => row.node_id));
        const edges = (device.transitions || []).filter(row => ids.has(row.source_surface_id) && ids.has(row.target_surface_id)).slice(0, transitionsLeft);
        transitionsLeft -= edges.length;
        const labels = new Map(nodes.map(row => [row.node_id, row.label || row.node_id]));
        const stats = device.build;
        const statsHtml = stats?.available
          ? `${esc(_wbCopy('build_saved', 'Latest saved build observation', 'Последнее сохранённое состояние сборки'))} · ${esc(new Date(stats.observed_at * 1000).toLocaleString())}: ${esc(_wbCopy('build_processed', 'Processed', 'Обработано'))}: ${Number(stats.processed)} · ${esc(_wbCopy('build_pending', 'Pending', 'Ждёт'))}: ${Number(stats.pending)} · ${esc(_wbCopy('build_foreign', 'Skipped as foreign', 'Пропущено как чужое'))}: ${Number(stats.skipped_foreign)} · ${esc(_wbCopy('build_failed', 'Errors', 'Ошибка'))}: ${Number(stats.failed)}${stats.complete ? '' : ` · ${esc(_wbCopy('build_partial', 'Partial coverage', 'Неполный обзор'))}`}`
          : esc(_wbCopy('device_build_unavailable', 'Saved build counts for this device are unavailable', 'Сохранённые счётчики сборки этого устройства недоступны'));
        return `<details open><summary>${esc(_wbCopy('kind_device', 'Device', 'Устройство'))}: ${esc(device.device_ref)}${device.current ? ` (${esc(_wbCopy('candidate_this_device', 'this computer', 'этот компьютер'))})` : ''} · ${nodes.length} ${esc(_wbCopy('candidate_nodes', 'candidate nodes', 'узлов-кандидатов'))} · ${edges.length} ${esc(_wbCopy('candidate_transitions', 'transitions', 'переходов'))}</summary>
          <p>${statsHtml}</p>
          <ul class="rg-candidate-nodes">${nodes.map(row => candidateNodeHtml(device.device_ref, row, reasons)).join('')}</ul>
          <ul>${edges.map(row => `<li>${esc(labels.get(row.source_surface_id))} → ${esc(labels.get(row.target_surface_id))} — ${esc(reasons(row))}</li>`).join('')}</ul>
        </details>`;
      }).join('')}
      ${devices.length ? '' : `<p>${esc(_wbCopy('candidates_empty', 'No validated active recording candidates yet', 'Пока нет проверенных действующих кандидатов записей'))}</p>`}
      ${candidates.truncated ? `<p>${esc(_wbCopy('candidate_limit', 'Candidate overview limit reached', 'Достигнут предел обзора кандидатов'))}</p>` : ''}
    </section>`;
  }

  function _renderCandidates() {
    const host = document.getElementById('resourceGraphCandidates');
    if (!host) return;
    if (!host.dataset.candidateEvents) {
      host.dataset.candidateEvents = '1';
      host.addEventListener('change', (event) => {
        const box = event.target.closest('input[data-candidate-node]');
        if (!box) return;
        const item = {device: box.dataset.candidateDevice, node: box.dataset.candidateNode, label: box.dataset.candidateLabel};
        _candidateCompare = _candidateCompare.filter(other => other.device !== item.device || other.node !== item.node);
        // A third tick replaces the older of the two.
        if (box.checked) _candidateCompare = _candidateCompare.concat(item).slice(-2);
        _renderCandidates();
      });
      host.addEventListener('click', (event) => {
        if (!event.target.closest('[data-candidate-clear]')) return;
        _candidateCompare = [];
        _renderCandidates();
      });
    }
    host.innerHTML = candidateHtml(_graph);
  }

  function _renderFallback(unavailable = false) {
    const box = document.getElementById('resourceGraphFallback');
    const cyEl = document.getElementById('resourceGraphCy');
    if (!box) return;
    _destroyCy();
    const status = document.getElementById('resourceGraphStatus');
    if (status) status.hidden = !_assemblyWaitText(_bodyAssembly());
    box.hidden = false;
    if (cyEl) cyEl.style.display = 'none';
    const nodes = (_graph?.nodes || []).filter(node => _nodePassesFilters(node) &&
      (_nodeMatchesSearch(node) || (_graph?.surfaces || []).some(surface =>
        surface.belongs_to_node_id === node.node_id && _matchesSearch(surface.label || surface.title || surface.surface_kind))));
    box.innerHTML = `${unavailable ? `<div class="rg-notice" role="status">${esc(_wbCopy('canvas_unavailable', 'Canvas unavailable. The same graph is shown as a list.', 'Холст недоступен. Тот же граф показан списком.'))}
      <button class="btn rg-btn" type="button" id="resourceGraphRetry">${esc(_wbCopy('retry','Try again','Попробовать снова'))}</button></div>` : ''}
      ${_searchScope() ? `<div class="rg-search-scope rg-notice" role="status">${esc(_searchScope())}</div>` : ''}
      ${nodes.length > _maxElements() ? `<div class="rg-notice">${esc(_shownCount(_maxElements(), nodes.length))}</div>` : ''}
      <div class="rg-resource-list">${nodes.slice(0, _maxElements()).map(node => {
        const surfaces = (_graph.surfaces || []).filter(surface => surface.belongs_to_node_id === node.node_id &&
          _surfacePassesFilters(surface) && _matchesSearch(surface.label || surface.title || surface.surface_kind));
        return `<section class="rg-resource-row"><button type="button" class="rg-resource-heading" data-node-id="${esc(node.node_id)}"><strong>${esc(_nodeLabel(node, node.node_kind))}</strong>
          <span>${esc(_wbCopy('surfaces','Surfaces','Поверхности'))}: ${Number(node.surface_count || 0)}</span></button>
          <div class="mgr-meta rg-shown-count">${esc(_shownCount(Math.min(40, surfaces.length), Number(node.surface_count || 0)))}</div>
          <div class="rg-surface-list">${surfaces.slice(0, 40).map(surface => `<button type="button" class="rg-surface-item" data-surface-id="${esc(surface.surface_id)}">${esc(surface.label || surface.title || surface.surface_kind)}</button>`).join('')}</div>
          ${Number(node.surface_count || 0) > surfaces.slice(0,40).length ? `<button class="btn rg-btn" type="button" data-expand-node="${esc(node.node_id)}">${esc(_wbCopy('expand', 'Open surfaces', 'Открыть поверхности'))} (${Number(node.surface_count || 0)})</button>` : ''}</section>`;
      }).join('') || `<div class="mgr-empty">${esc(_searchScope() ? _wbCopy('no_loaded_matches','No matches in loaded windows','В загруженных окнах совпадений нет') : _wbCopy('no_matches','No matching resources','Ресурсы не найдены'))}</div>`}</div>`;
    box.querySelector('#resourceGraphRetry')?.addEventListener('click', () => { _listView = false; renderGraph(); });
    box.querySelectorAll('[data-node-id]').forEach(button => button.addEventListener('click', () => selectNode(button.dataset.nodeId)));
    box.querySelectorAll('[data-surface-id]').forEach(button => button.addEventListener('click', () => selectSurface(button.dataset.surfaceId)));
    box.querySelectorAll('[data-expand-node]').forEach(button => button.addEventListener('click', () => expandNode(button.dataset.expandNode)));
  }

  function _bodyAssembly() {
    return typeof _bodyServicesState !== 'undefined' ? _bodyServicesState?.assembly : null;
  }

  function _assemblyWaitText(assembly) {
    if (assembly?.running) return '';
    const last = assembly?.last;
    const reason = last?.status === 'waiting' ? last.reason : last?.status;
    switch (reason) {
      case 'no_model':
        return _wbCopy('recognition_no_model', 'Recognition is unavailable: no eligible graph model (no_model).', 'Сборка ожидает: нет модели графа.');
      case 'local_not_loaded':
        return _wbCopy('recognition_local_not_loaded', 'Assembly is waiting: the model does not load or Ollama is unreachable.', 'Сборка ожидает: модель не загружается или Ollama не отвечает.');
      case 'graph_model_changed':
        return _wbCopy('recognition_profile_changed', 'The selected graph model has changed.', 'Сборка ожидает: назначение модели изменилось.');
      case 'model_unavailable':
        return _wbCopy('recognition_model_unavailable', 'The model did not answer the recognition request.', 'Сборка ожидает: модель не отвечает на запрос распознавания.');
      case 'graph_assembly_busy':
        return _wbCopy('recognition_graph_assembly_busy', 'Another process is processing the graph.', 'Сборка ожидает: другой процесс обрабатывает граф.');
      case 'graph_requires_ollama':
        return _wbCopy('recognition_graph_requires_ollama', 'Automatic assembly requires an Ollama profile.', 'Сборка ожидает: для автоматической сборки нужен профиль Ollama.');
      case 'local_no_vision':
        return _wbCopy('recognition_local_no_vision', 'Assembly is waiting: the model lacks vision.', 'Сборка ожидает: у модели нет vision.');
      case 'probe_required':
        return _wbCopy('recognition_probe_required', 'Assembly is waiting for a successful model probe.', 'Сборка ожидает: модель не прошла пробу.');
      case 'local_profile_invalid':
        return _wbCopy('recognition_profile_invalid', 'The local profile is invalid.', 'Сборка ожидает: параметры локального профиля некорректны.');
      case 'local_identity_unavailable':
        return _wbCopy('recognition_identity_unavailable', 'The local model identity could not be verified.', 'Сборка ожидает: не удалось подтвердить идентичность локальной модели.');
      case 'koan_busy':
        return _wbCopy('recognition_koan_busy', 'Assembly is waiting: Koan is busy.', 'Сборка ожидает: Koan занят.');
      default:
        return last?.status === 'waiting' && reason
          ? _wbCopy('recognition_waiting', 'Assembly is waiting', 'Сборка ожидает') + ': ' + reason : '';
    }
  }

  function refreshAssemblyStatus() {
    if (_graphMode !== 'resources' || !_graph || _graph.success === false) return;
    _renderStatus(_visibleResourceElements);
    const fallback = document.getElementById('resourceGraphFallback');
    const status = document.getElementById('resourceGraphStatus');
    if (status && fallback && !fallback.hidden && !_assemblyWaitText(_bodyAssembly())) status.hidden = true;
  }

  function _renderStatus(elements) {
    _visibleResourceElements = elements;
    const host = document.getElementById('resourceGraphStatus');
    if (!host) return;
    const total = Number(_graph?.summary?.surfaces || 0);
    const assembly = _bodyAssembly();
    const wait = _assemblyWaitText(assembly);
    const noResources = !(_graph?.nodes || []).length && !Number(_graph?.summary?.graph_nodes || 0) && total === 0;
    if (wait || noResources) {
      host.hidden = false;
      host.classList.add('rg-notice');
      host.setAttribute('role', 'status');
      const recognition = wait || (assembly?.running
        ? _wbCopy('recognition_running','Resource recognition is in progress.','Идёт распознавание ресурсов.')
        : _wbCopy('recognition_incomplete','Resource recognition is not complete.','Распознавание ресурсов ещё не завершено.'));
      const observations = _temporaryGraphs(_graph).some(graph => _temporaryNodes(graph).length > 0);
      host.textContent = recognition + ' ' + (observations
        ? _wbCopy('retained_before_recognition','Retained observations are available in Temporary graphs. These counts describe recognized resources.','Сохранённые наблюдения доступны во временных графах. Эти счётчики относятся к распознанным ресурсам.')
        : _wbCopy('recognized_counts_only','These counts describe recognized resources; recording availability is shown in Temporary graphs.','Эти счётчики относятся к распознанным ресурсам; наличие записей показано во временных графах.'));
      return;
    }
    if (_searchScope()) {
      host.hidden = false;
      host.classList.add('rg-notice');
      host.setAttribute('role', 'status');
      host.textContent = _searchScope();
      return;
    }
    const shown = elements.filter(row => row.data.kind === 'surface').length;
    const bounded = total > shown && !_search && (_segment === 'all' || _segment === 'surfaces');
    host.hidden = !bounded && (total > 5 || _search || _segment !== 'all');
    host.classList.toggle('rg-notice', bounded && total > _maxElements());
    host.textContent = bounded && total > 5
      ? (total > _maxElements()
        ? _wbCopy('bounded', 'Large graph: open a program to explore its surfaces.', 'Большой граф: откройте программу, чтобы посмотреть её поверхности.')
        : _wbCopy('overview', 'Open a program to explore its surfaces.', 'Откройте программу, чтобы посмотреть её поверхности.')) + ` ${shown} / ${total}`
      : _wbCopy('starting', 'Your graph is taking shape as you use applications.', 'Граф растёт по мере работы с приложениями.');
    host.setAttribute('role','status');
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

  function _temporaryGraphs(graph) {
    const rows = new Map(_temporaryArchive);
    for (const row of graph?.candidates?.graphs || []) rows.set(row.graph_id, _mergeTemporaryGraph(rows.get(row.graph_id),row));
    return [...rows.values()].sort((a,b) =>
      (b.observed_at || 0) - (a.observed_at || 0) || String(a.session || a.graph_id).localeCompare(String(b.session || b.graph_id)));
  }

  function _mergeTemporaryGraph(old, row) {
    if (!old) return row;
    const merged = {...old,...row,historical:row.historical ?? old.historical};
    const unique = rows => [...new Map(rows.map(item => [JSON.stringify(item),item])).values()];
    const mergeEvidence = (before,after,key,isNode) => {
      const byId = new Map((before || []).map(item => [item[key],item]));
      for (const item of after || []) {
        const prior = byId.get(item[key]);
        if (!prior) { byId.set(item[key],item); continue; }
        const combined = {...prior,...item};
        if (isNode && ('occurrences' in prior || 'occurrences' in item)) {
          const occurrences = new Map();
          for (const occurrence of [...(prior.occurrences || []),...(item.occurrences || [])]) {
            const identity = JSON.stringify([occurrence.device_ref,occurrence.session,
              occurrence.source_node_id,occurrence.source_state_id,occurrence.picture_ref]);
            const existing = occurrences.get(identity);
            occurrences.set(identity,existing ? {...existing,...occurrence,
              historical:!!(existing.historical && occurrence.historical)} : occurrence);
          }
          combined.occurrences = [...occurrences.values()];
          combined.observation_count = combined.occurrences.length;
          const pictures = combined.occurrences.filter(entry => entry.picture || entry.picture_ref);
          combined.picture = pictures.length > 0;
          if (pictures.length) {
            const latest = pictures.slice().sort((a,b) =>
              Number(b.observed_at || 0) - Number(a.observed_at || 0) ||
              String(b.session || '').localeCompare(String(a.session || '')))[0];
            combined.picture_ref = latest.picture_ref;
            combined.picture_session = latest.session;
            combined.picture_source_node_id = latest.source_node_id;
            combined.picture_historical = !!latest.historical;
          }
        }
        if ('source_transitions' in prior || 'source_transitions' in item) {
          const sources = new Map();
          for (const source of [...(prior.source_transitions || []),...(item.source_transitions || [])]) {
            const identity = JSON.stringify([source.session,source.transition_id]);
            const existing = sources.get(identity);
            sources.set(identity,existing ? {...existing,...source,
              historical:!!(existing.historical && source.historical),
              occurrences:unique([...(existing.occurrences || []),...(source.occurrences || [])]),
              recorded_actions:unique([...(existing.recorded_actions || []),...(source.recorded_actions || [])])} : source);
          }
          combined.source_transitions = [...sources.values()];
          combined.occurrences = unique(combined.source_transitions.flatMap(source => source.occurrences || []));
          combined.recorded_actions = unique(combined.source_transitions.flatMap(source => source.recorded_actions || []));
          combined.occurrence_count = combined.source_transitions.reduce((sum,source) => sum + Math.max(1,source.occurrences?.length || 0),0);
          combined.actions_status = combined.recorded_actions.length ? 'recorded' : 'unavailable';
        } else if ('recorded_actions' in prior || 'recorded_actions' in item) {
          combined.recorded_actions = unique([...(prior.recorded_actions || []),...(item.recorded_actions || [])]);
        }
        byId.set(item[key],combined);
      }
      return [...byId.values()];
    };
    for (const [field,key] of [['nodes','node_id'],['observed_states','node_id'],['transitions','transition_id'],['state_transitions','transition_id']]) {
      merged[field] = mergeEvidence(old[field],row[field],key,field === 'nodes' || field === 'observed_states');
    }
    return merged;
  }

  function _historyItemCount(rows) {
    return [...rows].reduce((sum,row) => sum + ['nodes','observed_states','transitions','state_transitions'].reduce((count,key) => count + (row[key]?.length || 0),0),0);
  }

  function _rememberTemporaryGraphs(rows) {
    for (const row of rows || []) {
      if (!row?.graph_id) continue;
      if (!_temporaryArchive.has(row.graph_id) && _temporaryArchive.size >= MAX_HISTORY_GRAPHS) {
        _historyLimitReached = true;
        continue;
      }
      const merged = _mergeTemporaryGraph(_temporaryArchive.get(row.graph_id),{...row,historical:true});
      const candidate = new Map(_temporaryArchive).set(row.graph_id,merged);
      if (_historyItemCount(candidate.values()) > MAX_HISTORY_ITEMS) { _historyLimitReached = true; continue; }
      _temporaryArchive.set(row.graph_id, merged);
    }
  }

  function _historyControls() {
    const devices = _graph?.candidates?.devices || [];
    return devices.map((device,index) => {
      const ref = device.device_ref;
      if (!ref) return '';
      const page = _historyPages.get(ref);
      const done = page?.loaded && !page.next_cursor;
      const label = page?.loading ? _wbCopy('history_loading','Loading older recordings…','Загрузка старых записей…') : done ? _wbCopy('history_done','End of available history','Конец доступной истории') : _wbCopy('history_load','Load older recordings','Загрузить старые записи');
      const status = page?.error || (page?.partial ? _wbCopy('history_partial','Partial history','История неполная') : '') || '';
      return `<button type="button" class="btn rg-btn" data-rg-history="${esc(ref)}"${page?.loading || done || _historyLimitReached ? ' disabled' : ''}>${esc(label)} · ${esc(_wbCopy('device','Device','Устройство'))} ${index + 1}</button><span class="mgr-meta">${esc(status)}${page?.reason ? ' · ' + esc(page.reason) : ''}${page?.next_cursor ? ' · ' + esc(_wbCopy('history_more','More recordings available','Есть ещё записи')) : ''}</span>`;
    }).join('') + (_historyLimitReached ? `<span class="mgr-meta">${esc(_wbCopy('history_limit','View limit reached (100 environment graphs or 2000 observations/transitions). Loaded history is retained; reload to start a new view.','Достигнут лимит просмотра (100 графов окружений или 2000 наблюдений/переходов). Загруженная история сохранена; обновите страницу для нового просмотра.'))}</span>` : '');
  }

  async function _loadOlderHistory(device) {
    if (!(_graph?.candidates?.devices || []).some(row => row.device_ref === device)) return;
    const previous = _historyPages.get(device) || {};
    if (_temporaryArchive.size >= MAX_HISTORY_GRAPHS) _historyLimitReached = true;
    if (previous.loading || (previous.loaded && !previous.next_cursor) || _historyLimitReached) return;
    const page = {...previous, loading:true, error:null};
    let generation = _historyGeneration;
    _historyPages.set(device,page);
    _renderToolbar();
    try {
      const params = new URLSearchParams({device,limit:String(Math.min(5,MAX_HISTORY_GRAPHS - _temporaryArchive.size))});
      if (previous.next_cursor) params.set('cursor',previous.next_cursor);
      const response = await fetch(`/api/resource-graph/candidate-history?${params}`);
      const data = await response.json();
      if (generation !== _historyGeneration) return;
      if (!response.ok || data.success === false || !Array.isArray(data.graphs) || data.history?.device_ref !== device) {
        if (data.error === 'stale_history_cursor') {
          page.next_cursor = null;
          page.loaded = false;
          throw new Error(_wbCopy('history_changed','History changed. Load again to restart pagination; loaded records are retained.','История изменилась. Повторите загрузку с начала; загруженные записи сохранены.'));
        }
        throw new Error(data.error || 'history_load_failed');
      }
      const editsChanged = _acceptEditsRevision(data.edits_revision);
      generation = _historyGeneration;
      if (editsChanged) {
        _graph = null;
        _historyPages.set(device,page);
      }
      _rememberTemporaryGraphs(data.graphs.map(row => ({...row,historical:true})));
      const reasons = [data.history.reason,...(data.history.omissions || []).map(row => [row.session,row.reason].filter(Boolean).join(': '))].filter(Boolean);
      Object.assign(page,{loaded:true,next_cursor:data.history.next_cursor || null,partial:!!data.history.partial,reason:reasons.join(' · ') || null});
      if (_temporaryArchive.size >= MAX_HISTORY_GRAPHS && page.next_cursor) _historyLimitReached = true;
    } catch (error) {
      page.error = error.message || 'history_load_failed';
    } finally {
      page.loading = false;
      if (generation === _historyGeneration) {
        _renderToolbar();
        renderGraph();
        if (!_graph) {
          await _waitForLoading();
          if (!_graph) await load();
        }
      }
    }
  }

  function _acceptEditsRevision(revision) {
    if (revision == null) return false;
    if (_editsRevision === null) {
      _editsRevision = revision;
      return false;
    }
    if (_editsRevision === revision) return false;
    _editsRevision = revision;
    _historyGeneration++;
    _temporaryArchive.clear();
    _historyPages.clear();
    _historyLimitReached = false;
    return true;
  }

  function _loadingFinished() {
    _loading = false;
    const waiters = _loadingWaiters;
    _loadingWaiters = [];
    waiters.forEach(resolve => resolve());
  }

  function _waitForLoading() {
    return _loading ? new Promise(resolve => _loadingWaiters.push(resolve)) : Promise.resolve();
  }

  function _chooseDefaultMode() {
    if (!_graphModeChosen) _graphMode = !(_graph?.nodes || []).length && !(_graph?.surfaces || []).length && _temporaryGraphs(_graph).length ? 'temporary' : 'resources';
  }

  function _activeTemporaryGraph() {
    const rows = _temporaryGraphs(_graph);
    const pinned = rows.find(row => row.graph_id === _temporaryGraphId);
    if (!pinned) _temporaryGraphId = null;
    return pinned || rows[0];
  }

  function _recordingOptions() {
    _activeTemporaryGraph();
    return `<option value=""${!_temporaryGraphId ? ' selected' : ''}>${esc(_wbCopy('recording_overview','Devices → applications → states','Устройства → приложения → состояния'))}</option>` +
      _temporaryGraphs(_graph).map((row,index) => `<option value="${esc(row.graph_id)}"${row.graph_id === _temporaryGraphId ? ' selected' : ''}>${esc(_environmentLabel(row,index))}</option>`).join('');
  }

  function _visibleTemporaryGraphs() {
    const active = _activeTemporaryGraph();
    return _temporaryGraphId ? (active ? [active] : []) : _temporaryGraphs(_graph);
  }

  function _recordingLabel(row, index = 0) {
    if (row.environment_ref) return _environmentLabel(row,index);
    const date = row.observed_at ? new Date(row.observed_at * 1000).toLocaleString() : _wbCopy('unknown_date','Date unavailable','Дата неизвестна');
    const devices = [...new Set(_temporaryGraphs(_graph).map(item => item.device_ref))];
    const device = row.current ? _wbCopy('this_device','This device','Это устройство') : `${_wbCopy('device','Device','Устройство')} ${devices.indexOf(row.device_ref) + 1}`;
    return `${date} · ${device} · ${index + 1}`;
  }

  function _environmentLabel(row, index = 0) {
    const device = row.current ? _wbCopy('this_device','This device','Это устройство') :
      `${_wbCopy('device','Device','Устройство')} ${index + 1}`;
    return `${_wbCopy('environment','Environment','Окружение')} · ${device}`;
  }

  async function _deleteTemporaryGraph(nodeId = null) {
    if (_deleteBusy) return;
    const graph = _activeTemporaryGraph();
    if (!graph?.graph_id || (nodeId == null && !_temporaryGraphId && _temporaryGraphs(_graph).length !== 1)) return;
    if (nodeId != null && !_temporaryNodes(graph).some(row => row.node_id === nodeId)) return;
    const subject = nodeId == null ? _wbCopy('delete_graph_subject','temporary graph','временный граф') :
      _wbCopy('delete_node_subject','node','узел');
    const prompt = _formatCopy('delete_temporary_confirm',
      'Delete {subject} from the temporary graph? Saved recordings will remain.',
      'Удалить {subject} из временного графа? Сохранённые записи останутся.', {subject});
    if (!window.confirm(prompt)) return;
    _deleteBusy = true;
    _deleteError = '';
    _renderToolbar();
    try {
      const body = {graph_id:graph.graph_id};
      if (nodeId != null) body.node_id = nodeId;
      const response = await fetch('/api/resource-graph/temporary-delete', {
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),
      });
      const result = await response.json();
      if (!response.ok || result.success !== true || result.graph_id !== graph.graph_id ||
          (nodeId != null && result.node_id !== nodeId)) throw new Error(result.error || 'delete_failed');
      _temporaryArchive.clear();
      _historyPages.clear();
      _historyLimitReached = false;
      _editsRevision = null;
      _historyGeneration++;
      _temporaryGraphId = null;
      _graph = null;
      _closeInspector();
      await _waitForLoading();
      if (!await load()) throw new Error('graph_reload_failed');
    } catch (error) {
      _deleteError = _formatCopy('delete_temporary_failed',
        'Could not delete from temporary graph: {reason}',
        'Не удалось удалить из временного графа: {reason}', {reason:error.message || 'delete_failed'});
    } finally {
      _deleteBusy = false;
      _renderToolbar();
    }
  }

  // Both graph modes share the existing screenshot-card design.
  function _surfaceCardStyle(color) {
    return {width: 85, height: 54, padding: 5, 'corner-radius': 6,
          'font-size': 10, 'text-max-width': 86, 'text-wrap': 'wrap', 'text-valign': 'bottom', 'text-margin-y': -18,
          'background-image': node => {
            const gate = node.data('gate');
            const marker = gate ? `<circle cx="78" cy="7" r="4" stroke="${color(gate === 'broken' ? '--yellow' : '--green')}" stroke-width="2" fill="${gate === 'presumed' ? 'none' : color(gate === 'broken' ? '--yellow' : '--green')}"/>` : '';
            const svg = body => 'data:image/svg+xml,' + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="86" height="32">${body}</svg>`);
            const placeholder = svg(`<defs><pattern id="p" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="3" height="8" fill="${color('--border-light')}"/></pattern></defs><rect width="86" height="32" fill="url(#p)"/>`);
            return [node.data('thumbnail') || placeholder, svg(marker)];
          },
          'background-width': [86, 86], 'background-height': [32, 32],
          'background-position-y': ['8%', '8%'], 'background-clip': 'node'};
  }

  function _unpairedTemporaryScreen(row) {
    return row.kind === 'screen_observation' &&
      row.picture_context === 'desktop_capture_uia_unconfirmed' &&
      (!row.uia_status || row.uia_status === 'unknown') &&
      !row.container_surface_id && !row.program &&
      (!row.application_id || row.application_id === 'unpaired-screen-observations');
  }

  function _temporaryNodes(graph) {
    return [...(graph?.nodes || []), ...(graph?.observed_states || [])]
      .filter(row => !_unpairedTemporaryScreen(row));
  }

  function _temporaryHasUnpairedScreens(graphs) {
    return graphs.some(graph => [...(graph.nodes || []), ...(graph.observed_states || [])]
      .some(_unpairedTemporaryScreen));
  }

  function _temporaryEdges(graph) {
    const ids = new Set(_temporaryNodes(graph).map(row => row.node_id));
    return [...(graph?.transitions || []), ...(graph?.state_transitions || [])]
      .filter(row => ids.has(row.source_surface_id) && ids.has(row.target_surface_id));
  }

  function temporaryElements(graph) {
    if (!graph) return [];
    const nodes = _temporaryNodes(graph);
    const ids = new Set(nodes.map(row => row.node_id));
    return nodes.map(row => ({data: {id:row.node_id, label:row.observed_view_label || row.label || row.program || '', kind:'observation',
      observedState:row.kind === 'observed_state' ? 1 : 0,
      windowContext:(graph.observed_states || []).some(state => state.container_surface_id === row.node_id) ? 1 : 0,
      pictureUrl:row.picture && !(graph.observed_states || []).some(state => state.container_surface_id === row.node_id) ? _temporaryPictureUrl(graph,row) : '', shots:row.picture ? 1 : 0}}))
      .concat(_temporaryEdges(graph).filter(row => ids.has(row.source_surface_id) && ids.has(row.target_surface_id))
        .map(row => ({data:{id:row.transition_id, source:row.source_surface_id, target:row.target_surface_id, label:_temporaryTriggerLabel(row.recorded_actions?.[0] || row.occurrences?.[0]?.trigger), transitionKind:row.transition_kind || (row.causal_status === 'temporal_association_only' ? 'internal_state' : 'application_switch')}})));
  }

  function _temporaryPictureUrl(graph, row) {
    const origin = row.picture_session ? {device_ref:graph.device_ref,session:row.picture_session,
      source_node_id:row.picture_source_node_id,picture_ref:row.picture_ref,historical:row.picture_historical} :
      [...(row.occurrences || [])].filter(item => item?.picture_ref)
        .sort((a,b) => Number(b.observed_at || 0) - Number(a.observed_at || 0))[0] || row;
    const historical = origin.historical ?? graph.historical;
    const pictureRef = origin.picture_ref || row.picture_ref;
    const ref = row.kind === 'observed_state' || String(pictureRef || '').startsWith('ts-') ||
      (historical && pictureRef) ||
      (!origin.source_node_id && pictureRef)
      ? {state:pictureRef || origin.source_node_id || row.node_id}
      : {node:origin.source_node_id || row.source_node_id};
    return `/api/resource-graph/candidate-picture?${new URLSearchParams({device:origin.device_ref || graph.device_ref,...ref,session:origin.session || graph.session,...(historical ? {history:'1'} : {})})}`;
  }

  function _originalPictureLink(url) {
    if (_graph?.can_open_original_picture !== true || typeof url !== 'string' ||
        !/^\/api\/resource-graph\/(?:candidate-)?picture\?/.test(url)) return '';
    return `<a href="${esc(`${url}&view=original`)}" target="_blank" rel="noreferrer">${esc(_wbCopy('open_original_picture','Open original','Открыть оригинал'))}</a>`;
  }

  function _temporaryActionLabel(action) {
    const gesture = action?.gesture || action || {};
    const keys = Array.isArray(gesture.keys) ? gesture.keys.join(' + ') :
      typeof gesture.keys === 'string' ? gesture.keys :
      Array.isArray(gesture.key_codes) ? gesture.key_codes.join(' + ') :
      Array.isArray(gesture.codes) ? gesture.codes.join(' + ') : '';
    const pointText = point => Array.isArray(point) ? point.join(', ') :
      point && typeof point === 'object' && point.x != null && point.y != null ? `${point.x}, ${point.y}` : '';
    const position = pointText(gesture.position || action?.input_observation?.position || gesture.point);
    const endPosition = pointText(gesture.end_position);
    const button = gesture.button != null ? `${_wbCopy('mouse_button','Button','Кнопка')} ${gesture.button}` : '';
    const target = action?.target_observation?.control_type || action?.target_control_type;
    const count = gesture.count ?? gesture.presses ?? gesture.steps;
    return [_temporaryTriggerLabel(gesture), keys, button,
      position ? `${_wbCopy('pointer_from','Position','Позиция')} (${position})` : '',
      endPosition ? `${_wbCopy('pointer_to','To','До')} (${endPosition})` : '',
      gesture.axis ? `${_wbCopy('scroll_axis','Axis','Ось')} ${gesture.axis}` : '',
      count != null ? `${_wbCopy('input_count','Count','Количество')} ${count}` : '',
      gesture.wheel_delta != null ? `${_wbCopy('wheel_delta','Wheel delta','Прокрутка')} ${gesture.wheel_delta}` : '',
      gesture.duration_ms != null ? `${gesture.duration_ms} ms` : '',
      gesture.distance_px != null ? `${gesture.distance_px} px` : '',target].filter(Boolean).join(' · ');
  }

  function _temporaryActionDetail(action) {
    const field = (label, value) => value == null || value === '' ? '' :
      `<div><dt>${esc(label)}</dt><dd>${esc(String(value))}</dd></div>`;
    const edgeNames = {left:_wbCopy('edge_left','Left','Слева'),right:_wbCopy('edge_right','Right','Справа'),
      top:_wbCopy('edge_top','Top','Сверху'),bottom:_wbCopy('edge_bottom','Bottom','Снизу')};
    const anchor = (value, title) => {
      if (!value || value.status !== 'recorded_geometry') return '';
      const distance = axis => edgeNames[axis?.edge] && Number.isFinite(axis?.distance_px) ?
        `${edgeNames[axis.edge]}: ${axis.distance_px} px` : '';
      return `<div class="rg-action-anchor"><strong>${esc(title)}</strong><p>${esc([distance(value.horizontal),distance(value.vertical)].filter(Boolean).join(' · '))}</p>
        <dl class="rg-action-fields">${field(_wbCopy('action_monitor','Monitor','Монитор'),value.monitor)}
        ${field(_wbCopy('monitor_bounds','Recorded monitor bounds','Границы монитора при записи'),Array.isArray(value.monitor_rect) ? value.monitor_rect.join(', ') : null)}</dl></div>`;
    };
    const pointer = ['click','double_click','drag','scroll'].includes(action.kind);
    const target = action.target_element;
    const reasonLabels = {
      target_journal_unavailable:['Input target journal unavailable','Журнал цели ввода недоступен'],
      target_input_mismatch:['Input does not match the sample','Ввод не соответствует образцу'],
      target_stamp_mismatch:['Input timestamps do not match','Метки времени ввода не совпадают'],
      target_clock_mismatch:['Input clocks do not match','Часы ввода не совпадают'],
      target_window_mismatch:['Input windows do not match','Окна ввода не совпадают'],
      target_sample_stale:['UIA sample is stale','Образец UIA устарел'],
      target_sample_unavailable:['UIA sample unavailable','Образец UIA недоступен'],
      target_sample_unobserved:['UIA element was not observed','Элемент UIA не наблюдался'],
      target_read_clock_unverified:['UIA read clock unverified','Часы чтения UIA не подтверждены'],
      uia_read_after_input:['UIA was read after the input','UIA прочитана после ввода'],
      target_window_unverified:['Sample window unverified','Окно образца не подтверждено'],
      target_point_outside_sample:['Pointer is outside sampled bounds','Указатель вне границ образца'],
      read_late:['UIA read was delayed','Чтение UIA задержалось'],
      ancestors_incomplete:['Element hierarchy is incomplete','Иерархия элемента неполная'],
      identity_fields_unavailable:['Identity fields unavailable','Признаки идентификации недоступны'],
      hit_rectangle_unavailable:['Hit bounds unavailable','Границы попадания недоступны'],
      press_outside_hit_rectangle:['Press is outside hit bounds','Нажатие вне границ попадания'],
      read_after_screen_changed:['UIA read after screen changed','UIA прочитана после изменения экрана'],
      no_automation_id_on_path:['Hierarchy has no Automation ID','В иерархии нет Automation ID'],
      hit_without_automation_id:['Hit element has no Automation ID','У элемента попадания нет Automation ID'],
    };
    const reasons = [...new Set([...(Array.isArray(action.target_reasons) ? action.target_reasons : []),
      ...(Array.isArray(target?.association_reasons) ? target.association_reasons : [])])].slice(0,24);
    const reasonsHtml = reasons.length ? `<ul class="mgr-meta">${reasons.map(reason => {
      const labels = reasonLabels[reason];
      return `<li>${esc(labels ? _wbCopy(`action_reason_${reason}`,labels[0],labels[1]) : String(reason))}</li>`;
    }).join('')}</ul>` : '';
    const targetFields = target ? [
      field(_wbCopy('control_type','Control type','Тип элемента'),target.control_type),
      field(_wbCopy('control_class','Class','Класс'),target.class_name),
      field('Automation ID',target.automation_id),
      field(_wbCopy('control_patterns','Patterns','Паттерны'),Array.isArray(target.patterns) ? target.patterns.join(', ') : null),
      field(_wbCopy('control_bounds','Element bounds','Границы элемента'),Array.isArray(target.rect) ? target.rect.join(', ') : null),
      field(_wbCopy('hit_bounds','Pointer hit bounds','Границы попадания мыши'),Array.isArray(target.hit_rect) ? target.hit_rect.join(', ') : null),
      field(_wbCopy('target_source','Observation source','Источник наблюдения'),target.target_source),
      field(_wbCopy('target_read_lag','UIA read delay','Задержка чтения UIA'),Number.isFinite(target.read_lag_ms) ? `${target.read_lag_ms} ms` : null),
    ].join('') : '';
    const path = Array.isArray(target?.ancestors) ? target.ancestors.slice(0,16).map(part =>
      [part.control_type,part.class_name,part.automation_id].filter(value=>typeof value === 'string' && value).join(' · ')).filter(Boolean) : [];
    return `<article class="rg-recorded-action"><p>${esc(_temporaryActionLabel(action))}</p>
      ${anchor(action.position_anchor,_wbCopy('nearest_edges','Position from nearest monitor edges','Позиция от ближайших краёв монитора'))}
      ${anchor(action.end_position_anchor,_wbCopy('end_nearest_edges','End position from nearest monitor edges','Конечная позиция от ближайших краёв монитора'))}
      ${pointer && !action.position_anchor ? `<p class="mgr-meta">${esc(_wbCopy('monitor_geometry_missing','Recorded monitor geometry unavailable; edge distances cannot be calculated.','Геометрия монитора при записи недоступна; расстояния до краёв не вычислены.'))}</p>` : ''}
      ${targetFields ? `<section class="rg-action-target"><strong>${esc(_wbCopy('recorded_uia_target','Observed UIA element','Наблюдавшийся элемент UIA'))}</strong>
        <dl class="rg-action-fields">${targetFields}</dl>
        ${path.length ? `<div class="mgr-meta">${esc(_wbCopy('control_path','Element hierarchy','Иерархия элемента'))}</div><ol>${path.map(part=>`<li>${esc(part)}</li>`).join('')}</ol>` : ''}
        <p class="mgr-meta">${esc(target.status === 'sampled' && target.association_status === 'associated_input' ? _wbCopy('target_matching_evidence','UIA sample associated with the input. An executable target has not yet been verified.','Образец UIA связан с вводом. Исполняемая цель ещё не подтверждена.') : _wbCopy('target_unverified','UIA sample: association with the clicked element is unverified.','Образец UIA: соответствие элементу, по которому нажали, не подтверждено.'))}</p></section>` : pointer ? `<p class="mgr-meta">${esc(_wbCopy('uia_target_missing','UIA element for this action was not recorded.','Элемент UIA для этого действия не записан.'))}</p>` : ''}
      ${reasonsHtml}
      </article>`;
  }

  function _temporaryTriggerLabel(trigger) {
    return ({keys:_wbCopy('key_input','Key input','Нажатие клавиш'), press:_wbCopy('mouse_input','Mouse click','Щелчок мышью'),
      double_click:_wbCopy('double_click','Double click','Двойной щелчок'), drag:_wbCopy('drag','Drag','Перетаскивание'), scroll:_wbCopy('scroll','Scroll','Прокрутка'), chord:_wbCopy('key_input','Key input','Нажатие клавиш'), click:_wbCopy('mouse_input','Mouse click','Щелчок мышью'), key:_wbCopy('key_input','Key input','Нажатие клавиш'), alt_tab:'Alt + Tab'})[trigger?.kind] || _wbCopy('unknown_trigger','Trigger not established','Причина не установлена');
  }

  function _temporaryTransitionDetail(id) {
    const graph = _visibleTemporaryGraphs().find(item => _temporaryEdges(item).some(edge => edge.transition_id === id));
    const row = _temporaryEdges(graph).find(edge => edge.transition_id === id);
    const panel = _detail();
    if (!row || !panel) { _closeInspector(); return; }
    _selected = {kind:'temporary-transition', id, graph:graph.graph_id};
    panel.hidden = false;
    const endpoint = (nodeId,label) => {
      const node = _temporaryNodes(graph).find(item => item.node_id === nodeId);
      if (!node) return '';
      const url = node.picture ? _temporaryPictureUrl(graph, node) : '';
      return `<section class="rg-transition-endpoint"><div class="resource-graph-col-title">${esc(label)}</div>
        <button type="button" class="btn" data-temporary-node="${esc(nodeId)}">${esc(node.label || node.program)}</button>
        ${url ? `<img class="rg-temporary-picture" src="${esc(url)}" alt="${esc(node.label)}">${_originalPictureLink(url)}` : `<p class="mgr-meta">${esc(_wbCopy('recording_no_picture','No frame saved for this recording','Кадр для этой записи не сохранён'))}</p>`}</section>`;
    };
    panel.innerHTML = `<div class="mgr-title">${esc(_wbCopy('observed_transition','Observed transition','Наблюдаемый переход'))}</div>
      <p class="rg-transition-kind">${esc((row.transition_kind === 'internal_state' || (!row.transition_kind && row.causal_status === 'temporal_association_only')) ? _wbCopy('internal_transition','Within application','Внутри приложения') : _wbCopy('application_transition','Between applications','Между приложениями'))}</p>
      <p>${esc(row.causal_status === 'temporal_association_only'
        ? _wbCopy('state_transition_observation','Saved observations of a state change. The cause and executable action have not been established.','Сохранённые наблюдения смены состояния. Причина и исполняемое действие ещё не установлены.')
        : _wbCopy('transition_observation','An observed change, not an executable action. Frames represent the windows in this recording; they may not be the exact instant of the transition.','Наблюдаемая смена окна. Кадры относятся к окнам этой записи и могут не совпадать с точным моментом перехода. Исполняемое действие ещё не построено.'))}</p>
      <div class="mgr-meta">${esc(_recordingLabel(graph))}</div>
      ${(row.recorded_actions || []).length ? `<section class="rg-recorded-actions"><div class="resource-graph-col-title">${esc(_wbCopy('recorded_actions','Recorded actions','Записанные действия'))}</div>${row.recorded_actions.map(_temporaryActionDetail).join('')}</section>` : `<p>${esc(_wbCopy('actions_unavailable','Recorded actions unavailable','Записанные действия недоступны'))}</p>`}
      ${endpoint(row.source_surface_id,_wbCopy('from','From','Откуда'))}${endpoint(row.target_surface_id,_wbCopy('to','To','Куда'))}
      <p>${esc(graph.environment_ref ? _wbCopy('observed_count_graph','Observations in this graph','Наблюдений в этом графе') : _wbCopy('observed_count','Observations in this recording','Наблюдений в этой записи'))}: ${Number(row.occurrence_count || 0)}</p>
      ${(row.occurrences || []).map(item => `<div class="rg-transition-occurrence"><strong>${esc(_temporaryActionLabel(item.trigger))}</strong><p>${esc(_temporaryVerdict(item.verdict))}</p>
        ${item.through_unobserved ? `<p>${esc(_wbCopy('observation_gap','An unobserved interval occurred','Есть ненаблюдаемый промежуток'))}</p>` : ''}
        <details class="rg-tech-details"><summary>${esc(_wbCopy('evidence_details','Observation details','Данные наблюдения'))}</summary><pre>${esc(JSON.stringify(item,null,2))}</pre></details></div>`).join('') || `<p>${esc(_temporaryTriggerLabel())}</p>`}
      ${row.occurrences_truncated ? `<p>${esc(_wbCopy('more_occurrences','Only the first 20 observations are shown','Показаны первые 20 наблюдений'))}</p>` : ''}
      <p class="mgr-meta">${esc((row.defer_reasons || []).map(_reasonText).join(' · '))}</p>`;
    panel.querySelectorAll('[data-temporary-node]').forEach(button => button.onclick = () => _temporaryDetail(button.dataset.temporaryNode));
    panel.querySelectorAll('img').forEach(img => img.onerror = () => {
      img.parentElement.hidden = true;
      img.parentElement.insertAdjacentHTML('afterend', `<p class="mgr-meta">${esc(_wbCopy('picture_unavailable','Screenshot unavailable','Скриншот недоступен'))}</p>`);
    });
    _wireInspectorChrome(panel);
    _syncInspectorSheet();
  }

  function _temporaryVerdict(verdict) {
    return ({element_identity:_wbCopy('verdict_element','Target element identified','Элемент назначения определён'),
      keys:_wbCopy('verdict_keys','Key combination observed','Сочетание клавиш зафиксировано'),
      keys_order_dependent:_wbCopy('verdict_key_order','Depends on key order','Зависит от порядка клавиш'),
      ambiguous_element:_wbCopy('verdict_ambiguous','Target element is ambiguous','Элемент назначения неоднозначен'),
      coordinates_only:_wbCopy('verdict_coordinates','Only pointer coordinates are known','Известны только координаты указателя')})[verdict] ||
      _wbCopy('unknown_trigger','Trigger not established','Причина не установлена');
  }

  function _temporaryDetail(nodeId) {
    const graph = _visibleTemporaryGraphs().find(item => _temporaryNodes(item).some(node => node.node_id === nodeId));
    const row = _temporaryNodes(graph).find(node => node.node_id === nodeId);
    if (!row) { _closeInspector(); return; }
    _selected = {kind:'temporary', id:nodeId, graph:graph.graph_id};
    const panel = _detail();
    if (!panel) return;
    panel.hidden = false;
    const unavailable = _wbCopy('recording_no_picture','No frame saved for this recording','Кадр для этой записи не сохранён');
    const url = _temporaryPictureUrl(graph,row);
    const container = _temporaryNodes(graph).find(node => node.node_id === row.container_surface_id);
    const children = _temporaryNodes(graph).filter(node => node.container_surface_id === nodeId);
    panel.innerHTML = `<div class="mgr-title">${esc(row.observed_view_label || row.label)}</div><p>${esc(_wbCopy('observations','Observations before recognition','Наблюдения до распознавания'))}</p>
      <div class="mgr-meta">${esc(row.program || container?.program)}</div><p>${esc((row.program || container?.program) ? _wbCopy('application_observed','Application identified from recording metadata; surface meaning is unconfirmed.','Приложение определено по метаданным записи; назначение поверхности не подтверждено.') : _wbCopy('application_unconfirmed','Application identity unconfirmed','Приложение не определено'))}</p><p>${esc(_recordingLabel(graph))}</p>
      ${row.kind === 'observed_state' ? `<p>${esc(_wbCopy('state_unrecognized','Observed application state. Its semantic identity has not been recognized.','Наблюдаемое состояние приложения. Его смысловое назначение ещё не распознано.'))}</p>
        ${container ? `<p>${esc(_wbCopy('state_container','Application window','Окно приложения'))}: <button type="button" class="btn" data-temporary-node="${esc(container.node_id)}">${esc(container.label)}</button></p>` : `<p>${esc(_wbCopy('state_container_unknown','Application window is unconfirmed in this view','Окно приложения не подтверждено в этом обзоре'))}</p>`}` : ''}
      <details class="rg-tech-details"><summary>${esc(_wbCopy('tech','Technical details','Технические детали'))}</summary>${esc(graph.device_ref)} · ${esc(graph.environment_ref || graph.session)}</details>
      ${children.length ? `<p>${esc(_wbCopy('window_context','Application window · observed views below','Окно приложения · наблюдаемые виды ниже'))}</p>` : row.picture ? `<div class="rg-picture-link"><img class="rg-temporary-picture" src="${esc(url)}" alt="${esc(row.label)}">${_originalPictureLink(url)}</div><div class="rg-picture-unavailable" hidden>${esc(unavailable)}</div>` : `<p>${esc(unavailable)}</p>`}
      <p class="mgr-meta">${esc((row.defer_reasons || []).map(_reasonText).join(' · '))}</p>
      <button type="button" class="btn rg-delete" data-rg-delete-node="${esc(row.node_id)}"${_deleteBusy ? ' disabled' : ''}>${esc(_wbCopy('delete_node','Delete node','Удалить узел'))}</button>
      ${children.length ? `<div class="resource-graph-col-title">${esc(_wbCopy('observed_states','Observed states','Наблюдаемые состояния'))}</div>${children.map(node => `<button type="button" class="btn" data-temporary-node="${esc(node.node_id)}">${esc(node.label)}</button>`).join('')}` : ''}
      <div class="resource-graph-col-title">${esc(_wbCopy('transitions','Transitions','Переходы'))}</div>
      ${_temporaryEdges(graph).filter(edge => edge.source_surface_id === nodeId || edge.target_surface_id === nodeId).map(edge => {
        const source = _temporaryNodes(graph).find(node => node.node_id === edge.source_surface_id);
        const target = _temporaryNodes(graph).find(node => node.node_id === edge.target_surface_id);
        return `<button type="button" class="btn rg-transition-link" data-temporary-transition="${esc(edge.transition_id)}">${esc(source?.label)} → ${esc(target?.label)}</button>`;
      }).join('')}`;
    panel.querySelectorAll('[data-temporary-node]').forEach(button => button.onclick = () => _temporaryDetail(button.dataset.temporaryNode));
    panel.querySelector('[data-rg-delete-node]')?.addEventListener('click', () => _deleteTemporaryGraph(row.node_id));
    panel.querySelectorAll('[data-temporary-transition]').forEach(button => button.onclick = () => _temporaryTransitionDetail(button.dataset.temporaryTransition));
    const img = panel.querySelector('.rg-temporary-picture');
    if (img) img.onerror = () => { img.parentElement.hidden = true; const message = panel.querySelector('.rg-picture-unavailable'); if (message) message.hidden = false; };
    _wireInspectorChrome(panel);
    _syncInspectorSheet();
  }

  function _renderTemporaryGraph() {
    const graph = _activeTemporaryGraph();
    const graphs = _visibleTemporaryGraphs();
    const overview = !_temporaryGraphId;
    const view = _temporaryGraphId || 'device-application-overview';
    const cyEl = document.getElementById('resourceGraphCy');
    const fallback = document.getElementById('resourceGraphFallback');
    const status = document.getElementById('resourceGraphStatus');
    const sameView = _cy && _temporaryCanvasView === view;
    const positions = new Map(), columns = new Map();
    if (sameView) _cy.nodes().toArray().forEach(node => {
      if (node.data('kind') === 'temporary_application') columns.set(node.id(), node.position().x);
      if (!node.isParent()) positions.set(node.data('temporaryLayoutKey') || node.id(), {...node.position()});
    });
    const viewport = sameView && _cy.pan ? {zoom:_cy.zoom(),pan:{..._cy.pan()}} : null;
    _destroyCy();
    const elements = [];
    const groups = new Map(), devices = new Map(), seen = new Set();
    const aliases = new Map(), contexts = new Map(), stateApplications = new Set();
    const applicationKey = (recording,row) => {
      const container = _temporaryNodes(recording).find(node => node.node_id === row.container_surface_id);
      return 'temporary-device:' + (recording.device_ref || 'unknown:' + recording.graph_id) + ':application:' + (row.application_id || container?.application_id || row.program || container?.program || row.node_id);
    };
    // Only one latest window/snapshot represents an application. Occurrence-specific
    // rows remain selectable through their recording and in historical inspectors.
    for (const recording of graphs) for (const row of _temporaryNodes(recording)) {
      const key = applicationKey(recording,row);
      if (row.kind === 'observed_state') { stateApplications.add(key); continue; }
      if (!contexts.has(key)) contexts.set(key,row.node_id);
      aliases.set(row.node_id,contexts.get(key));
    }
    // Recording filters scope evidence; only devices and applications partition the canvas.
    graphs.forEach(recording => {
      const deviceId = 'temporary-device:' + (recording.device_ref || 'unknown:' + recording.graph_id);
      if (!devices.has(deviceId)) {
        const label = recording.current ? _wbCopy('this_device','This device','Это устройство') : `${_wbCopy('device','Device','Устройство')} ${devices.size + 1}`;
        devices.set(deviceId, {data:{id:deviceId,label,kind:'temporary_device'}});
      }
      temporaryElements(recording).forEach(element => {
        if (seen.has(element.data.id)) return;
        seen.add(element.data.id);
        if (element.data.source) {
          element.data.source = aliases.get(element.data.source) || element.data.source;
          element.data.target = aliases.get(element.data.target) || element.data.target;
          elements.push(element); return;
        }
        const row = _temporaryNodes(recording).find(node => node.node_id === element.data.id);
        const container = _temporaryNodes(recording).find(node => node.node_id === row.container_surface_id);
        const program = row.program || container?.program || '';
        const appId = deviceId + ':application:' + (row.application_id || container?.application_id || program || row.node_id);
        if (aliases.has(row.node_id) && aliases.get(row.node_id) !== row.node_id) return;
        if (row.kind !== 'observed_state' && stateApplications.has(appId)) {
          element.data.windowContext = 1;
          element.data.pictureUrl = '';
        }
        if (!groups.has(appId)) {
          groups.set(appId, {data:{id:appId,parent:deviceId,label:program || _wbCopy('unknown_application','Application unconfirmed','Приложение не подтверждено'),kind:'temporary_application'}});
        }
        element.data.parent = appId;
        // The latest window receipt can replace its occurrence ID on every poll.
        // Its application slot remains stable; distinct states retain their own slots.
        element.data.temporaryLayoutKey = row.kind === 'observed_state' ? element.data.id : appId + ':window';
        elements.push(element);
      });
    });
    // Reuse logical application columns, allocating only currently free slots.
    // Never derive a fresh column from a previous leaf's maximum coordinate.
    const occupied = [...groups.keys()].filter(id => columns.has(id)).map(id => columns.get(id));
    [...groups.keys()].sort().forEach(id => {
      const group = groups.get(id);
      if (columns.has(id)) group.x = columns.get(id);
      else {
        group.x = 0;
        while (occupied.some(x => Math.abs(x - group.x) < 280)) group.x += 280;
        occupied.push(group.x);
      }
      const children = elements.filter(element => element.data.parent === id)
        .sort((a,b) => a.data.temporaryLayoutKey.localeCompare(b.data.temporaryLayoutKey));
      const occupiedRows = children.map(element => positions.get(element.data.temporaryLayoutKey))
        .filter(Boolean).map(position => position.y);
      children.forEach(element => {
        const previous = positions.get(element.data.temporaryLayoutKey);
        if (previous) element.position = previous;
        else {
          let y = 80;
          while (occupiedRows.some(row => Math.abs(row - y) < 115)) y += 115;
          element.position = {x:group.x,y};
          occupiedRows.push(y);
        }
      });
    });
    elements.unshift(...[...devices.values()].filter(device => [...groups.values()].some(group => group.data.parent === device.data.id)), ...[...groups.values()].map(({data}) => ({data})));
    if (status) {
      status.hidden = false;
      status.innerHTML = `<span class="rg-temporary-legend"><span>━━ ${esc(_wbCopy('internal_transition','Within application','Внутри приложения'))}</span><span>┄┄ ${esc(_wbCopy('application_transition','Between applications','Между приложениями'))}</span></span>${esc(_wbCopy('observations','Observations before recognition','Наблюдения до распознавания'))} · ${esc(overview ? _wbCopy('recording_overview','Devices → applications → states','Устройства → приложения → состояния') : _wbCopy('selected_environment','Environment selected','Выбрано окружение'))}${!overview && graph ? ' · ' + esc(_recordingLabel(graph)) : ''}${!overview && !graph?.environment_ref && graph?.graph_id !== _temporaryGraphs(_graph)[0]?.graph_id ? ' · ' + esc(_wbCopy('newer_recordings','Newer recordings are available','Есть более свежие записи')) : ''}${graphs.some(row => row.truncated) || _graph?.candidates?.truncated ? ' · ' + esc(_wbCopy('limited_recordings','Partial view: older observations may be outside the display limit','Частичный обзор: старые наблюдения могут не входить в лимит показа')) : ''}`;
    }
    if (_selected?.kind === 'temporary' || _selected?.kind === 'temporary-transition') {
      if (graphs.some(row => row.graph_id === _selected.graph)) {
        if (_selected.kind === 'temporary') _temporaryDetail(_selected.id);
        else _temporaryTransitionDetail(_selected.id);
      }
      else _closeInspector();
    }
    if (!elements.length || _listView || typeof window.cytoscape !== 'function') {
      if (cyEl) cyEl.style.display = 'none';
      if (fallback) {
        fallback.hidden = false;
        fallback.innerHTML = elements.length ? [...devices.values()].map(device => `<section class="rg-temporary-device"><h3>${esc(device.data.label)}</h3>${[...groups.values()].filter(group => group.data.parent === device.data.id).map(group => `<section class="rg-temporary-application"><h4>${esc(group.data.label)}</h4>${elements.filter(element => element.data.parent === group.data.id).map(element => `<button type="button" class="btn" data-temporary-node="${esc(element.data.id)}">${esc(element.data.label)}</button>`).join('')}</section>`).join('')}</section>`).join('') + elements.filter(element => element.data.source).map(element => {
          const from = elements.find(node => node.data.id === element.data.source);
          const to = elements.find(node => node.data.id === element.data.target);
          return `<button type="button" class="btn rg-transition-link" data-temporary-transition="${esc(element.data.id)}">${esc(from?.data.label)} → ${esc(to?.data.label)}</button>`;
        }).join('') : `<div class="mgr-empty">${esc(graph?.truncated ? _wbCopy('recording_budget','Observations exceed this projection limit','Наблюдения не вошли в лимит этой проекции') : (_temporaryHasUnpairedScreens(graphs) ? _wbCopy('no_paired_observations','No paired observations yet. Screen captures awaiting a confirmed association are not shown in the graph.','Пока нет согласованных наблюдений. Снимки экрана без подтверждённой связи не показаны в графе.') : _wbCopy('no_recording_observations','No retained observations in this recording','В этой записи нет сохранённых наблюдений')))}</div>`;
        fallback.querySelectorAll('[data-temporary-node]').forEach(button => button.onclick = () => _temporaryDetail(button.dataset.temporaryNode));
        fallback.querySelectorAll('[data-temporary-transition]').forEach(button => button.onclick = () => _temporaryTransitionDetail(button.dataset.temporaryTransition));
      }
      return;
    }
    if (fallback) fallback.hidden = true;
    cyEl.style.display = 'block';
    cyEl.replaceChildren();
    const tokens = getComputedStyle(document.documentElement);
    const color = name => tokens.getPropertyValue(name).trim();
    _cy = window.cytoscape({container:cyEl,elements,minZoom:0.15,maxZoom:1.5,wheelSensitivity:0.2,style:[
      {selector:'node',style:{label:'data(label)',shape:'round-rectangle',color:color('--text'),'background-color':color('--surface-bright'),'border-color':color('--border-light'),'border-width':1,..._surfaceCardStyle(color)}},
      {selector:':parent',style:{'background-image':'none','background-opacity':0.15,'border-style':'dashed','text-valign':'top','text-margin-y':-8,'text-max-width':230,'font-size':10,padding:24}},
      {selector:'node[kind = "temporary_device"]',style:{'border-style':'solid','border-width':2,'border-color':color('--text-dim'),padding:40}},
      {selector:'node[kind = "temporary_application"]',style:{'border-style':'solid','border-color':color('--purple'),padding:24}},
      {selector:'node[windowContext = 1]',style:{'background-image':'none',width:140,height:30,'text-valign':'center','text-margin-y':0}},
      {selector:'node[observedState = 1]',style:{'border-color':color('--accent'),'border-style':'dashed'}},
      {selector:'edge',style:{width:2,'curve-style':'bezier','target-arrow-shape':'triangle','line-color':color('--accent'),'target-arrow-color':color('--accent'),label:'data(label)','font-size':10,color:color('--text'),'text-background-color':color('--bg'),'text-background-opacity':1,'text-background-padding':4,'text-opacity':0,'overlay-padding':8}},
      {selector:'edge[transitionKind = "application_switch"]',style:{'line-style':'dashed','line-color':color('--purple'),'target-arrow-color':color('--purple')}},
      {selector:'edge:selected',style:{width:3,'text-opacity':1,'line-color':color('--yellow'),'target-arrow-color':color('--yellow')}},
      {selector:'node:selected',style:{'border-width':2,'border-color':color('--accent'),'background-color':color('--surface'),'underlay-color':color('--accent'),'underlay-opacity':0.14,'underlay-padding':4}}],layout:{name:'preset',directed:true,padding:40,spacingFactor:1}});
    _temporaryCanvasView = view;
    if (viewport) { _cy.zoom(viewport.zoom); _cy.pan(viewport.pan); }
    _cy.on('tap','node',event => { if (!event.target.isParent()) _temporaryDetail(event.target.id()); });
    _cy.on('tap','edge',event => _temporaryTransitionDetail(event.target.id()));
    _cy.on('mouseover','edge',event => event.target.style('text-opacity',1));
    _cy.on('mouseout','edge',event => { if (!event.target.selected()) event.target.style('text-opacity',0); });
    const updateZoom = () => {
      const output = document.getElementById('resourceGraphZoomValue');
      if (output) output.textContent = `${Math.round(_cy.zoom() * 100)}%`;
    };
    _cy.on('zoom', updateZoom);
    updateZoom();
    _hydrateThumbnails(_cy, true);
  }

  function renderGraph() {
    const candidatesHost = document.getElementById('resourceGraphCandidates');
    if (candidatesHost) { candidatesHost.hidden = true; candidatesHost.innerHTML = ''; }
    const root = document.getElementById('resourceGraphWorkbench');
    if (root) root.dataset.graphMode = _graphMode;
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
    if (_graphMode === 'temporary') {
      _renderTemporaryGraph();
      return;
    }
    if (_listView || typeof window.cytoscape !== 'function') {
      _renderStatus([]);
      _renderFallback(typeof window.cytoscape !== 'function');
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
    _renderStatus(elements);
    _destroyCy();
    // The loading placeholder is independent of Cytoscape's previous container.
    if (cyEl) cyEl.replaceChildren();
    const tokens = getComputedStyle(document.documentElement);
    const color = (name) => tokens.getPropertyValue(name).trim();
    // Cytoscape's color parser drops rgba alpha; opacity is a separate property.
    const alpha = name => {
      const match = color(name).match(/^rgba\([^,]+,[^,]+,[^,]+,\s*([\d.]+)\)$/);
      return match ? Number(match[1]) : 1;
    };
    try {
    _cy = window.cytoscape({
      container: cyEl,
      elements,
      style: [
        {selector: 'node', style: {label: 'data(label)', shape: 'round-rectangle',
          'text-valign': 'center', 'text-halign': 'center', 'text-wrap': 'ellipsis', 'text-max-width': 150,
          'font-size': 12, color: color('--text'), 'background-color': color('--surface-bright'),
          'border-color': color('--border-light'), 'border-opacity': alpha('--border-light'), 'border-width': 1, width: 160, height: 52}},
        {selector: ':parent', style: {'text-valign': 'top', 'text-halign': 'center', 'text-margin-x': 0,
          'text-margin-y': -8, 'background-opacity': 0.25, padding: 22, 'corner-radius': 10,
          'border-style': 'dashed', 'border-color': color('--purple'), 'border-opacity': 0.4, 'font-weight': 600}},
        {selector: 'node[kind = "device"]', style: {'border-style': 'solid', 'border-color': color('--border-light'),
          'background-opacity': 1, 'background-color': color('--surface-bright'), 'corner-radius': 6}},
        {selector: 'node[kind = "surface_group"]', style: {'font-size': 11, width: 120, height: 44}},
        {selector: 'node[kind = "surface"]', style: _surfaceCardStyle(color)},
        {selector: 'node[gate = "confirmed"]', style: {width: 84, 'border-color': color('--green'), 'border-opacity': 1, 'border-width': 2}},
        {selector: 'node[gate = "presumed"]', style: {width: 84, 'border-color': color('--green'), 'border-opacity': 1, 'border-style': 'dashed', 'border-width': 2}},
        {selector: 'node[gate = "broken"]', style: {width: 84, 'border-color': color('--yellow'), 'border-opacity': 1, 'border-style': 'dashed', 'border-width': 2}},
        {selector: 'edge', style: {width: 1.5, 'line-color': color('--border-light'), 'target-arrow-color': color('--text-dim'),
          'target-arrow-shape': 'triangle', 'curve-style': 'bezier', label: 'data(label)', 'font-size': 10,
          color: color('--text'), 'text-background-color': color('--bg'), 'text-background-opacity': 1, 'text-background-padding': 4,
          'text-opacity': 0}},
        {selector: 'edge[type = "transition"]', style: {'line-color': color('--accent-hover')}},
        {selector: 'edge[cross = 1]', style: {'line-style': 'dashed'}},
        {selector: 'node:selected', style: {'background-color': color('--surface-hover'),
          'border-width': 2, 'border-color': color('--border-focus'), 'border-opacity': alpha('--border-focus'),
          'underlay-color': color('--accent'), 'underlay-opacity': 0.16, 'underlay-padding': 3}},
        {selector: 'node[kind = "surface"]:selected', style: {width: 84}},
        {selector: 'edge:selected', style: {'text-opacity': 1, 'line-color': color('--yellow')}},
      ],
      layout: {name: 'preset'},
      minZoom: 0.15,
      maxZoom: 3,
      wheelSensitivity: 0.2,
    });
    _bindCyEvents();
    _runLayout();
    _cy.fit(undefined, 40);
    const updateZoom = () => {
      const output = document.getElementById('resourceGraphZoomValue');
      if (output) output.textContent = `${Math.round(_cy.zoom() * 100)}%`;
    };
    _cy.on('zoom', updateZoom);
    updateZoom();
    _hydrateThumbnails(_cy);
    } catch (_error) {
      _renderFallback(true);
    }
  }

  function _shotUrl(path) {
    return `/api/data/file?path=${encodeURIComponent(String(path || ''))}`;
  }

  async function _loadScreenshots(surfaceId, signal) {
    const qs = new URLSearchParams({surface_id: surfaceId});
    const response = await fetch(`/api/resource-graph/surface-screenshots?${qs}`, {signal});
    if (!response.ok) throw new Error('screenshots_unavailable');
    return response.json();
  }

  function _imageAvailable(url, signal) {
    return new Promise(resolve => {
      const picture = new Image();
      const finish = loaded => {
        clearTimeout(timer);
        signal.removeEventListener('abort', abort);
        picture.onload = picture.onerror = null;
        if (!loaded) picture.src = '';
        resolve(loaded);
      };
      const abort = () => finish(false);
      const timer = setTimeout(abort, 8000);
      signal.addEventListener('abort', abort, {once: true});
      picture.onload = () => finish(true);
      picture.onerror = abort;
      if (signal.aborted) abort();
      else picture.src = url;
    });
  }

  async function _hydrateThumbnails(cy, temporary = false) {
    const pending = cy.nodes(temporary ? '[kind="observation"][shots > 0]' : '[kind="surface"][shots > 0]').toArray();
    if (!pending.length) return;
    const controller = new AbortController();
    _thumbnailAbort = controller;
    const {signal} = controller;
    // Limit both metadata and image loads; a new render cancels the old queue.
    const worker = async () => {
      while (pending.length && _cy === cy && !signal.aborted) {
        const node = pending.shift();
        try {
          let url = node.data('pictureUrl');
          if (!temporary) {
            const shots = await _loadScreenshots(node.id().slice(SURFACE_PREFIX.length), signal);
            const shot = (shots.screenshots || []).find(row => row.exists && (row.url || row.path));
            if (!shot || signal.aborted) continue;
            url = shot.url || _shotUrl(shot.path);
          }
          if (!url || signal.aborted) continue;
          if (await _imageAvailable(url, signal) && _cy === cy && !signal.aborted) node.data('thumbnail', url);
        } catch (_error) { /* Keep the unavailable-image placeholder. */ }
      }
    };
    await Promise.all(Array.from({length: Math.min(4, pending.length)}, worker));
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
    panel.classList.remove('rg-content-memory');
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
        || Number(node.surface_count || 0) > surfaces.filter(s => !s._grouped).length
        || (Number((_graph?.surface_groups || {})[node.node_id] || 0) > 0 && !_graph?.surfaces?.length),
      );
      panel.innerHTML = `<div class="mgr-title">${esc(_nodeLabel(node))}</div>
        <div class="mgr-meta">${esc(({device: _wbCopy('device','Device','Устройство'), application: _wbCopy('application','Application','Программа'), website: _wbCopy('website','Website','Сайт'), service: _wbCopy('service','Service','Сервис')})[node.node_kind] || _wbCopy('resource','Resource','Ресурс'))} · ${esc(_wbCopy('surfaces','Surfaces','Поверхности'))}: ${Number(node.surface_count || surfaces.length)}</div>
        <div class="mgr-meta rg-shown-count">${esc(_shownCount(surfaces.filter(s => !s._grouped).length, Number(node.surface_count || 0)))}</div>
        ${canExpand ? `<button type="button" class="btn" id="resourceGraphExpandNode">${esc(_wbCopy('expand', 'Expand node', 'Развернуть узел'))}</button>` : ''}
        <details class="rg-tech-details"><summary>${esc(_wbCopy('tech', 'Technical details', 'Технические детали'))}</summary><code>${esc(node.node_id)}</code></details>
        ${surfaces.map((s) => {
          if (s._grouped) {
            return `<div class="mgr-meta">${esc(_wbCopy('surfaces', 'Surfaces', 'Поверхности'))}: ${Number(s._count || 0)}</div>`;
          }
          return `<button type="button" class="resource-graph-node" data-surface-id="${esc(s.surface_id)}" style="margin-top:6px">
            <div>${esc(s.label || s.title || s.surface_kind || _wbCopy('surface','Surface','Поверхность'))}</div>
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
      const hasMemory = /^node:(?:device-[0-9a-f]{32}:(?:container:)?)?[0-9a-f]{64}$/.test(surface?.surface_id || '');
      const {incoming, outgoing} = _transitionsForSurface(target.id);
      panel.innerHTML = `<div class="mgr-loading"><span class="mgr-spinner"></span></div>`;
      _wireInspectorChrome(panel);
      let shots;
      try { shots = await _loadScreenshots(target.id); }
      catch (_error) { shots = {screenshots: [], unavailable: true}; }
      // An older response must not reopen a closed inspector or replace a newer selection.
      if (_selected !== target || panel.hidden) return;
      const gallery = (shots.screenshots || []).map((shot) => (
        shot.exists
          ? `<div><img class="resource-graph-shot" src="${esc(shot.url || _shotUrl(shot.path))}" alt="" loading="lazy">${_originalPictureLink(shot.url)}</div>`
          : `<div class="resource-graph-shot missing">${esc(_wbCopy('shot_missing','Screenshot unavailable','Снимок недоступен'))}</div>`
      )).join('');
      const owner = (_graph?.nodes || []).find(node => node.node_id === surface?.belongs_to_node_id);
      const gates = (_graph?.gates || []).filter(gate => gate.to_surface_id === target.id);
      const receipt = shots.last_visual_verdict || surface?.last_visual_verdict;
      const verdict = _verdictText(receipt);
      const verdictTitle = ['new', 'same', 'changed', 'skip', 'repeat'].includes(receipt?.verdict)
        ? _wbCopy('last_applied_verdict', 'Last applied verdict', 'Последний применённый вердикт')
        : _wbCopy('understood', 'How I understood this', 'Как я это понял');
      const fields = [
        [_wbCopy('type','Type','Тип'), _surfaceType(surface?.surface_kind)],
        [_wbCopy('application','Application','Программа'), surface?.program || (owner ? _nodeLabel(owner, '') : '') || _wbCopy('no_program','No application','Без программы')],
        [_wbCopy('device','Device','Устройство'), surface?.device_ref && surface.device_ref !== 'unknown' ? surface.device_ref : _wbCopy('this_computer','This computer','Этот компьютер')],
        [_wbCopy('observation_count','Observations','Наблюдения'), Number(surface?.count || 0)],
        [_wbCopy('last_seen','Last seen','Последний раз'), surface?.last_seen || '—'],
        [_wbCopy('state','State','Состояние'), _stateText(surface?.state)],
      ];
      panel.innerHTML = `<div class="mgr-title">${esc(surface?.label || surface?.title || surface?.surface_kind || _wbCopy('surface','Surface','Поверхность'))}</div>
        ${fields.map(([label, value]) => `<div class="mgr-meta rg-surface-field">${esc(label)}: ${esc(String(value))}</div>`).join('')}
        <div class="mgr-meta">${esc(_wbCopy('screenshots','Screenshots','Скриншоты'))}: ${Number(surface?.screenshot_count || 0)}</div>
        ${gates.map(gate => `<div class="mgr-meta">${esc(_wbCopy('entry','Entry','Вход'))}: ${esc(({confirmed: _wbCopy('confirmed','Confirmed','Подтверждён'), presumed: _wbCopy('presumed','Presumed','Предположительный'), broken: _wbCopy('broken','Broken','Нарушен')})[gate.state] || _wbCopy('unknown','Unknown','Неизвестно'))}</div>`).join('')}
        <div class="rg-understood"><div class="resource-graph-col-title">${esc(verdictTitle)}</div><div class="mgr-meta rg-readiness">${esc(verdict)}</div></div>
        ${hasMemory ? `<button type="button" class="btn rg-btn" id="resourceGraphSurfaceMemory">${esc(_wbCopy('surface_memory', 'Content of this surface', 'Содержимое этой поверхности'))}</button>` : ''}
        <details class="rg-tech-details"><summary>${esc(_wbCopy('tech', 'Technical details', 'Технические детали'))}</summary><code>${esc(target.id)}</code></details>
        <div class="resource-graph-shots rg-shot-strip">${gallery || `<div class="mgr-empty">${esc(shots.unavailable ? _wbCopy('shots_unavailable', 'Could not load screenshots', 'Не удалось загрузить снимки') : _wbCopy('no_shots', 'No screenshots', 'Нет скриншотов'))}</div>`}</div>
        <div class="resource-graph-edges" style="margin-top:8px">
          <div class="resource-graph-col-title">${esc(_wbCopy('incoming','Incoming','Входящие'))}</div>
          ${_transitionListHtml(incoming, _wbCopy('no_transitions', 'No transitions', 'Нет переходов'))}
          <div class="resource-graph-col-title" style="margin-top:6px">${esc(_wbCopy('outgoing','Outgoing','Исходящие'))}</div>
          ${_transitionListHtml(outgoing, _wbCopy('no_transitions', 'No transitions', 'Нет переходов'))}
        </div>`;
      panel.querySelector('#resourceGraphSurfaceMemory')?.addEventListener('click', () => _showSurfaceMemory(surface));
      _wireInspectorChrome(panel);
    }
  }

  // UIA names and text are untrusted data. This entire view uses textContent.
  function _contentNode(tag, text, parent, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = String(text);
    if (className) node.className = className;
    if (parent) parent.appendChild(node);
    return node;
  }

  function _contentFields(parent, value) {
    const labels = {name:'Имя', text:'Текст', value:'Значение', control_type:'Тип UIA',
      automation_id:'UIA AutomationId', runtime_id:'UIA RuntimeId', properties:'Свойства', content:'Содержимое',
      order:'Порядок', index:'Позиция', pinned:'Закреплено', app_ref:'Приложение',
      parent_ref:'Родитель', state_ref:'Состояние', source:'Источник',
      identity_confidence:'Уверенность идентичности', identity_basis:'Основание идентичности',
      first_seen:'Первое наблюдение', last_seen:'Последнее наблюдение',
      revision_count:'Редакции', occurrence_count:'Наблюдения', identity_quality:'Надёжность идентичности',
      ambiguity_count:'Неоднозначные совпадения', semantic_role:'Смысловая роль',
      source_ref:'Источник (ref)', source_index:'Позиция в источнике', detail:'Записанные данные',
      scope_ref:'Область идентичности (ref)', seq:'Номер', is_pinned:'Закреплено',
      window:'Окно', title:'Заголовок', app:'Приложение', process:'Процесс', process_name:'Процесс', program:'Программа',
      help_text:'Подсказка', item_status:'Статус', item_type:'Тип элемента', text_status:'Доступность текста',
      content_revisions:'Редакции текста', property_revisions:'Редакции свойств', order_revisions:'Редакции порядка', occurrences:'Наблюдения',
      selected:'Выбран', enabled:'Доступен', focused:'В фокусе', toggle_state:'Переключатель',
      position_in_set:'Позиция', size_of_set:'Размер списка', sibling_index:'Позиция среди соседей'};
    const human = new Set(['name','text','value','control_type','identity_quality',
      'ambiguity_count','semantic_role','window','title','app','process','process_name','program','help_text','item_status','item_type',
      'text_status','pinned','is_pinned','selected','enabled','focused','toggle_state','position_in_set','size_of_set','sibling_index',
      'source_index','seq','content_revisions','property_revisions','order_revisions','occurrences']);
    const dl = _contentNode('dl', undefined, parent, 'rg-content-fields');
    const technical = {};
    Object.entries(value || {}).forEach(([key, data]) => {
      if (['content','source','detail','window'].includes(key) && data && typeof data === 'object') {
        const section = _contentNode('section', undefined, parent);
        _contentNode('h5', labels[key], section);
        _contentFields(section, data);
        return;
      }
      if (!human.has(key) || (data !== null && typeof data === 'object')) {
        technical[key] = data; return;
      }
      _contentNode('dt', labels[key] || key, dl);
      const dd = _contentNode('dd', undefined, dl);
      if (data !== null && typeof data === 'object') {
        _contentNode('pre', JSON.stringify(data, null, 2), dd);
      } else {
        let text = data === null ? '—' : data;
        if (key === 'identity_quality') text = ({stable:'Подтверждённый устойчивый ID',
          local:'Локальный указатель; совпадение предварительное',
          observed_composite:'Совпадающие наблюдаемые признаки; устойчивый ID не подтверждён',
          ambiguous_observed_slot:'Неоднозначный слот наблюдения; устойчивый ID не подтверждён',
          occurrence:'Только это наблюдение; идентичность неоднозначна'})[data] || data;
        if (key === 'semantic_role' && data === 'unknown') text = 'Не установлена';
        if (key === 'text_status') text = ({observed:'Сохранён наблюдаемый текст',withheld:'Текст скрыт'})[data] || data;
        _contentNode('span', text, dd);
      }
    });
    if (Object.keys(technical).length) {
      const details = _contentNode('details', undefined, parent, 'rg-content-technical');
      _contentNode('summary', 'Технические данные и идентификаторы', details);
      _contentNode('pre', JSON.stringify(technical, null, 2), details);
    }
  }

  function _contentFilterButtons(parent, row) {
    for (const [label, app, container] of [['То же приложение', row.app_ref, ''],
      ['Тот же родитель', row.app_ref || '', row.parent_ref]]) {
      if (!(label === 'То же приложение' ? app : container)) continue;
      const button = _contentNode('button', label, parent, 'btn rg-btn');
      button.type = 'button';
      button.addEventListener('click', () => {
        _contentApp = app; _contentParent = container; _showContentMemory(0);
      });
    }
  }

  function _surfaceMemoryButton(label, parent, action) {
    const button = _contentNode('button', label, parent, 'btn rg-btn');
    button.type = 'button';
    button.addEventListener('click', action);
  }

  function _renderSurfaceMemoryPage(target, page) {
    const {surface, cursors, body} = target;
    const coverage = page.coverage;
    const coverageLabel = {
      known: _wbCopy('coverage_known', 'Known for the checked sources', 'Известно по проверенным источникам'),
      partial: _wbCopy('coverage_partial', 'Partial', 'Частичное'),
      unknown: _wbCopy('coverage_unknown', 'Unknown', 'Неизвестное'),
    };
    const fieldLabel = {
      content: _wbCopy('content', 'Content', 'Содержимое'),
      property: _wbCopy('properties', 'Properties', 'Свойства'),
      order: _wbCopy('order', 'Order', 'Порядок'),
    };
    body.replaceChildren();
    const status = _contentNode('p', undefined, body, 'mgr-meta');
    status.setAttribute('role', 'status');
    _contentNode('span', _wbCopy('coverage', 'Coverage', 'Покрытие') + ' · ' + coverageLabel[coverage.status], status);
    for (const [fields, label] of [[coverage.unknown, _wbCopy('fields_unknown', 'Unknown fields', 'Неизвестные поля')],
      [coverage.redacted, _wbCopy('fields_redacted', 'Restricted fields', 'Скрытые поля')]]) {
      if (fields?.length) {
        _contentNode('span', ' · ' + label + ' · ' + fields.map(field => fieldLabel[field] || field).join(', '), status);
      }
    }
    const time = coverage.data_time ?? coverage;
    if (time.start != null && time.end != null) {
      _contentNode('p', [_wbCopy('source_time', 'Recorded time range', 'Интервал записанных данных'),
        time.clock_domain, String(time.start) + ' – ' + String(time.end)].filter(Boolean).join(' · '), body, 'mgr-meta');
    }
    for (const item of page.items) {
      const card = _contentNode('article', undefined, body, 'rg-content-item');
      for (const [field, values] of Object.entries(item.fields || {})) {
        const section = _contentNode('section', undefined, card);
        _contentNode('h4', fieldLabel[field] || field, section);
        _contentFields(section, item.evidence ? values.value : values);
      }
      if (item.evidence_truncated || item.partial) {
        _contentNode('p', _wbCopy('surface_evidence_partial', 'Some observations are omitted.', 'Часть наблюдений опущена.'),
          card, 'rg-content-caution');
      }
    }
    if (!page.items.length) _contentNode('p', _wbCopy('surface_memory_empty',
      'No saved content is available for this surface.', 'Для этой поверхности нет доступного сохранённого содержимого.'), body);
    if (cursors.length > 1) _surfaceMemoryButton(_wbCopy('previous', 'Previous', 'Назад'), body, () =>
      _showSurfaceMemory(surface, cursors.slice(0, -1)));
    if (page.next_cursor) _surfaceMemoryButton(_wbCopy('next', 'Next', 'Далее'), body, () =>
      _showSurfaceMemory(surface, [...cursors, page.next_cursor]));
  }

  async function _loadSurfaceMemory(target) {
    if (target.pending || target.failed) return;
    target.pending = true;
    const {surface, cursors, body} = target;
    const node = surface.surface_id;
    const cursor = cursors.at(-1);
    const params = new URLSearchParams({node: node, limit: '30'});
    if (cursor) params.set('cursor', cursor);
    let reason;
    try {
      const response = await fetch(`/api/resource-graph/content-memory?${params}`,
        {cache: 'no-store', credentials: 'same-origin'});
      const result = await response.json();
      if (_selected !== target || _detail()?.hidden) return;
      reason = response.status === 403 ? 'denied' : response.status === 409 ? 'changed'
        : cursor && response.status === 503 ? 'restart' : '';
      const page = result.page;
      if (!response.ok || !result.success || page?.node !== node || !Array.isArray(page.items)
          || !['known', 'partial', 'unknown'].includes(page.coverage?.status)) throw new Error('scoped_content_unavailable');
      const snapshot = JSON.stringify(page);
      if (snapshot !== target.snapshot) {
        _renderSurfaceMemoryPage(target, page);
        target.snapshot = snapshot;
      }
    } catch (_error) {
      if (_selected !== target || _detail()?.hidden) return;
      target.failed = true;
      target.snapshot = null;
      body.replaceChildren();
      const message = reason === 'denied'
        ? _wbCopy('surface_memory_owner', 'Open the local owner interface to view this content.',
          'Откройте локальный интерфейс владельца, чтобы посмотреть содержимое.')
        : reason === 'changed'
          ? _wbCopy('surface_memory_changed', 'The page is out of date. Reload from the first page.',
            'Страница устарела. Откройте первую страницу заново.')
          : reason === 'restart'
            ? _wbCopy('surface_memory_restart', 'Could not reload this page. Try again from the first page.',
              'Не удалось обновить страницу. Откройте первую страницу заново.')
            : _wbCopy('surface_memory_failed', 'Could not load saved content for this surface.',
            'Не удалось загрузить сохранённое содержимое этой поверхности.');
      _contentNode('p', message, body).setAttribute('role', 'status');
      if (reason !== 'denied') _surfaceMemoryButton(_wbCopy('retry', 'Try again', 'Повторить'), body,
        () => _showSurfaceMemory(surface, ['restart', 'changed'].includes(reason) ? [null] : cursors));
    } finally {
      target.pending = false;
    }
  }

  function _showSurfaceMemory(surface, cursors = [null]) {
    const panel = _detail();
    if (!panel) return;
    _contentRequest++;
    panel.hidden = false;
    panel.classList.add('rg-content-memory');
    panel.replaceChildren();
    _contentNode('h3', _wbCopy('surface_memory', 'Content of this surface', 'Содержимое этой поверхности'), panel);
    _contentNode('p', [surface.label || surface.title, surface.device_ref].filter(Boolean).join(' · '), panel);
    _contentNode('code', surface.surface_id, panel);
    _surfaceMemoryButton(_wbCopy('back_to_surface', 'Back to surface', 'К поверхности'), panel,
      () => selectSurface(surface.surface_id));
    const body = _contentNode('section', undefined, panel);
    _contentNode('p', _wbCopy('loading', 'Loading…', 'Загрузка…'), body).setAttribute('role', 'status');
    _wireInspectorChrome(panel);
    const target = {kind: 'content-memory', surface, cursors, body};
    _selected = target;
    return _loadSurfaceMemory(target);
  }

  async function _showContentMemory(offset = _contentOffset, id = '', historyOffset = 0) {
    const panel = _detail();
    if (!panel) return;
    const request = ++_contentRequest;
    _selected = {kind:'content-memory', id};
    _contentOffset = offset;
    panel.hidden = false;
    panel.classList.add('rg-content-memory');
    panel.replaceChildren();
    _contentNode('h3', _wbCopy('content_memory','Content memory','Память содержимого'), panel);
    _contentNode('p', _wbCopy('content_local','Local recorded content · read only',
      'Локально сохранённое содержимое · только чтение'), panel);
    const status = _contentNode('p', _wbCopy('loading','Loading…','Загрузка…'), panel);
    status.setAttribute('role', 'status');
    _wireInspectorChrome(panel);
    const params = new URLSearchParams({offset:String(offset), limit:'30'});
    if (id) params.set('id', id);
    if (id) params.set('history_offset', String(historyOffset));
    if (_contentApp) params.set('app_ref', _contentApp);
    if (_contentParent) params.set('parent_ref', _contentParent);
    try {
      const response = await fetch(`/api/resource-graph/content-memory?${params}`,
        {cache:'no-store', credentials:'same-origin'});
      const result = await response.json();
      if (request !== _contentRequest || _selected?.kind !== 'content-memory' || panel.hidden) return;
      if (!response.ok || !result.success) throw new Error('unavailable');
      status.remove();
      const button = (label, action, disabled = false) => {
        const node = _contentNode('button', label, panel, 'btn rg-btn');
        node.type = 'button'; node.disabled = disabled; node.addEventListener('click', action);
        return node;
      };
      if (id) {
        button('← Список', () => _showContentMemory(offset));
        const item = result.item || {};
        _contentNode('h4', item.content_revisions?.at(-1)?.detail?.name || 'Сохранённый элемент', panel);
        const {content_revisions, property_revisions, order_revisions, occurrences,
          history_counts, history_truncated, history_page, ...fields} = item;
        _contentFields(panel, fields);
        _contentFields(panel, {source:occurrences?.at(-1)?.source || {}, ...history_counts});
        _contentFilterButtons(panel, item);
        if (item.identity_quality === 'ambiguous_observed_slot') {
          _contentNode('p', 'Неоднозначное соответствие: слот объединяет точное совпадение содержимого и порядковый номер среди дубликатов. Это не устойчивый ID элемента. Изменение закрепления или других свойств может относиться к разным неразличимым элементам.', panel, 'rg-content-caution');
        }
        for (const [field, label, values] of [['content_revisions', 'Редакции текста', content_revisions],
          ['property_revisions', 'Изменения свойств и закрепления', property_revisions],
          ['order_revisions', 'Изменения порядка', order_revisions],
          ['occurrences', 'Наблюдения: приложение, состояние и источник', occurrences]]) {
          const section = _contentNode('details', undefined, panel);
          _contentNode('summary', `${label} (${Array.isArray(values) ? values.length : 0} / ${history_counts?.[field] ?? '…'})`, section);
          if (history_truncated?.[field]) _contentNode('p', 'Показана часть истории. Страницы идут от новых записей к старым.', section);
          if (Array.isArray(values)) values.forEach((row, index) => {
            _contentNode('h5', `#${index + 1}`, section);
            _contentFields(section, row);
          });
        }
        const count = Math.max(0, ...Object.values(history_counts || {}));
        button('← Новее', () => _showContentMemory(offset, id, Math.max(0, historyOffset - 30)), historyOffset === 0);
        button('Старее →', () => _showContentMemory(offset, id, historyOffset + 30), historyOffset + 30 >= count);
        return;
      }
      if (_contentApp || _contentParent) button('Сбросить фильтры', () => {
        _contentApp = ''; _contentParent = ''; _showContentMemory(0);
      });
      const filterDetails = _contentNode('details', undefined, panel, 'rg-content-technical');
      _contentNode('summary', 'Технические фильтры по идентификаторам', filterDetails);
      const filters = _contentNode('form', undefined, filterDetails, 'rg-content-filters');
      const inputs = [];
      for (const [label, current] of [['Приложение (ref)', _contentApp], ['Родитель (ref)', _contentParent]]) {
        const field = _contentNode('label', label, filters);
        const input = _contentNode('input', undefined, field);
        input.value = current; input.maxLength = 200; inputs.push(input);
      }
      const apply = _contentNode('button', 'Показать', filters, 'btn rg-btn');
      apply.type = 'submit';
      filters.addEventListener('submit', event => {
        event.preventDefault(); _contentApp = inputs[0].value.trim(); _contentParent = inputs[1].value.trim();
        _showContentMemory(0);
      });
      const page = result.page || {};
      const rows = page.items || [];
      _contentNode('p', rows.length ? `${offset + 1}–${offset + rows.length} / ${page.total ?? '…'}` :
        'Сохранённых элементов для этого фильтра нет. Содержимое появится после наблюдения приложения.', panel);
      for (const row of rows) {
        const card = _contentNode('article', undefined, panel, 'rg-content-item');
        const open = _contentNode('button', row.content?.name || row.content?.text || 'Элемент без сохранённого имени', card, 'btn rg-btn');
        open.type = 'button';
        open.addEventListener('click', () => _showContentMemory(offset, row.id || row.item_id));
        _contentFields(card, row);
        _contentFilterButtons(card, row);
      }
      button('← Назад', () => _showContentMemory(Math.max(0, offset - 30)), offset === 0);
      button('Далее →', () => _showContentMemory(offset + 30),
        page.total !== undefined ? offset + rows.length >= page.total : rows.length < 30);
    } catch (_) {
      if (request !== _contentRequest || panel.hidden) return;
      status.textContent = _wbCopy('content_unavailable','Content memory unavailable on this device.',
        'Память содержимого недоступна. Откройте локальный интерфейс на этом компьютере.');
      const retry = _contentNode('button', 'Повторить', panel, 'btn rg-btn');
      retry.type = 'button'; retry.addEventListener('click', () => _showContentMemory(offset, id, historyOffset));
    }
  }

  function _wireInspectorChrome(panel) {
    const chrome = `<div class="rg-inspector-chrome">
      ${_useTouchInspector() ? `<button type="button" class="btn rg-btn" id="resourceGraphInspectorHalf" aria-label="${esc(_wbCopy('half_height','Half height','Половина высоты'))}">½</button>
      <button type="button" class="btn rg-btn" id="resourceGraphInspectorFull" aria-label="${esc(_wbCopy('full_height','Full height','Полная высота'))}">⤢</button>` : ''}
      <button type="button" class="btn rg-btn" id="resourceGraphCloseInspector">${esc(_wbCopy('close', 'Close', 'Закрыть'))}</button>
    </div>`;
    panel.insertAdjacentHTML('afterbegin', chrome);
    panel.scrollTop = 0;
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
    if (_graph?.graph !== 'general') {
      _renderMode = 'transition-focus';
      renderGraph();
    }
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
    if (!main || (document.getElementById('resourceGraphWorkbench') && document.getElementById('resourceGraphStatus'))) return;
    main.innerHTML = `<div class="rg-workbench" id="resourceGraphWorkbench">
      <div class="rg-toolbar" id="resourceGraphToolbar"></div>
      <div id="resourceGraphFilterSheet" class="rg-filter-sheet" hidden></div>
      <div id="resourceGraphStatus" class="rg-status" hidden></div>
      <div id="resourceGraphCandidates"></div>
      <div class="rg-canvas-wrap">
        <div id="resourceGraphCy"></div>
        <div id="resourceGraphFallback" class="rg-fallback-list" hidden></div>
        <div class="rg-legend" aria-label="${esc(_wbCopy('legend','Graph legend','Легенда графа'))}">
          <span class="rg-key-entry">${esc(_wbCopy('entry','Entry point','Точка входа'))}</span>
          <span class="rg-key-presumed">${esc(_wbCopy('presumed','Possible entry','Предполагаемый вход'))}</span>
          <span>${esc(_wbCopy('links','Solid: within a program · Dashed: between programs','Сплошная: внутри программы · Пунктир: между программами'))}</span>
        </div>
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
    if (_loading) return false;
    _loading = true;
    const generation = _historyGeneration;
    if (typeof workspaceMgr !== 'undefined' && workspaceMgr.open) {
      workspaceMgr.open('resource-graph', {refresh: true});
    }
    ensureShell();
    const preserveTemporary = _graphMode === 'temporary' && !!_graph;
    const cyEl = document.getElementById('resourceGraphCy');
    if (cyEl && !preserveTemporary) {
      cyEl.innerHTML = '<div class="mgr-loading" style="padding:24px"><span class="mgr-spinner"></span></div>';
    }
    const sheet = document.getElementById('resourceGraphFilterSheet');
    if (sheet) sheet.hidden = true;
    if (!preserveTemporary && _selected?.kind !== 'content-memory') _closeInspector();
    _focusNodeId = null;
    _focusSurfaceId = null;
    _renderMode = 'overview';
    try {
      const response = await fetch(url || graphUrl());
      const next = await response.json();
      if (generation !== _historyGeneration) return false;
      if (response.ok === false || next.success === false) throw new Error(next.error || 'graph_load_failed');
      if (!_acceptEditsRevision(next?.candidates?.edits_revision)) _rememberTemporaryGraphs(_graph?.candidates?.graphs);
      _graph = next;
      _rememberTemporaryGraphs(_graph?.candidates?.graphs);
      _chooseDefaultMode();
      _renderMode = String(_graph?.mode || 'overview');
      // A person may open content while the initial graph request is in flight.
      // That graph response does not own the content inspector or its request.
      if (!preserveTemporary && _selected?.kind !== 'content-memory') _selected = null;
      _renderToolbar();
      renderGraph();
      return true;
    } catch (e) {
      if (preserveTemporary) return false;
      _destroyCy();
      if (cyEl) {
        cyEl.innerHTML = `<div class="mgr-empty">${esc(e.message || 'load failed')}</div>`;
      }
      return false;
    } finally {
      _loadingFinished();
      _schedulePoll();
    }
  }

  function _schedulePoll() {
    if (_pollTimer !== null || typeof setTimeout !== 'function') return;
    _pollTimer = setTimeout(async () => {
      _pollTimer = null;
      const host = _main();
      if (!host || host.isConnected === false) return;
      if (!document.hidden && !host.hidden && !_loading) {
        _loading = true;
        const generation = _historyGeneration;
        try {
          const pollUrl = _graph?.mode === 'node_detail' && _focusNodeId
            ? `/api/resource-graph/graph?${new URLSearchParams({mode: 'node_detail', node_id: _focusNodeId, profile: _profile()})}`
            : graphUrl();
          const response = await fetch(pollUrl);
          if (!response.ok) throw new Error('graph_poll_failed');
          const next = await response.json();
          if (generation === _historyGeneration && next.success &&
              JSON.stringify({...next, generated_at: null}) !== JSON.stringify({..._graph, generated_at: null})) {
            if (!_acceptEditsRevision(next?.candidates?.edits_revision)) _rememberTemporaryGraphs(_graph?.candidates?.graphs);
            _graph = next;
            _rememberTemporaryGraphs(_graph?.candidates?.graphs);
            _chooseDefaultMode();
            _renderToolbar();
            renderGraph();
          }
        } catch (_) { /* Preserve the latest validated view until the next poll. */ }
        finally {
          _loadingFinished();
          if (_selected?.surface && !_detail()?.hidden) _loadSurfaceMemory(_selected);
        }
      }
      _schedulePoll();
    }, 5000);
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
    refreshAssemblyStatus,
    selectNode,
    selectSurface,
    expandNode,
    toCytoscapeElements,
    temporaryElements,
  };
})();

window.resourceGraphWorkbench = resourceGraphWorkbench;
