// ═══════════════════════════════════════════════════
//  Init
// ═══════════════════════════════════════════════════
(async function init() {
  // Disable browser scroll restoration so cold loads / refreshes always start
  // at the bottom of the feed instead of jumping to a remembered scrollTop.
  try { if ('scrollRestoration' in history) history.scrollRestoration = 'manual'; } catch (_e) {}
  // Mobile sidebar only when layout width is real (WebView can report innerWidth=0 at first paint).
  const _applyInitialSidebarLayout = () => {
    const sidebar = document.getElementById('sidebar');
    if (!sidebar) return;
    const profile = typeof getCurrentUiProfile === 'function' ? getCurrentUiProfile() : 'desktop';
    if (profile === 'desktop') {
      sidebar.classList.remove('collapsed');
      return;
    }
    if (window.innerWidth > 0 && window.innerWidth <= 768) {
      sidebar.classList.add('collapsed');
    }
  };
  await loadUiManifest();
  _applyInitialSidebarLayout();
  await validateUiManifest();
  if (typeof workspaceMgr !== 'undefined' && workspaceMgr.init) workspaceMgr.init();
  if (typeof resourceGraphWorkbench !== 'undefined' && resourceGraphWorkbench.init) {
    resourceGraphWorkbench.init();
  }
  const hasModules = isUiTabPresent('modules');
  const hasUserRequests = isUiTabPresent('userrequests');
  const hasKernel = isUiTabPresent('kernel');
  const isKernelDebugRoute = typeof isUiDebugRouteActive === 'function' && isUiDebugRouteActive('kernel');
  const hasStacks = isUiTabPresent('stacks');
  const hasPersons = isUiTabPresent('persons');
  updateStatus();
  updateReflections();
  updateTokenStats();
  updateTasks();
  updateActivity();
  if (typeof onboardingMgr !== 'undefined') onboardingMgr.load();
  if (typeof privacyMgr !== 'undefined') privacyMgr.load();
  if (hasModules) {
    loadToolCategories();
    loadProjects();
  }
  feedLoad();
  connectEvents();
  initScrollDetection();
  if (hasUserRequests) userReqMgr.load();
  if (hasKernel && isKernelDebugRoute && typeof kernelMgr !== 'undefined') kernelMgr.load();
  if (hasStacks) stackMgr.load();
  if (hasStacks && typeof autonomyMgr !== 'undefined') autonomyMgr.load();
  if (hasPersons && typeof personMgr !== 'undefined') personMgr.load();
  setInterval(updateStatus, 60000);
  setInterval(updateReflections, 120000);
  setInterval(updateTokenStats, 60000);
  setInterval(updateTasks, 60000);
  setInterval(updateActivity, 120000);
  if (typeof onboardingMgr !== 'undefined') setInterval(() => onboardingMgr.load(), 120000);
  if (typeof privacyMgr !== 'undefined') setInterval(() => privacyMgr.load(), 120000);
  if (hasModules) setInterval(loadToolCategories, 300000);
  if (hasUserRequests) setInterval(() => userReqMgr.load(), 120000);
  if (hasKernel && typeof kernelMgr !== 'undefined') {
    setInterval(() => {
      if (document.getElementById('tabKernel')?.classList.contains('active')) kernelMgr.loadApprovals();
    }, 120000);
  }
  if (hasStacks) setInterval(() => stackMgr.load(), 60000);
  if (hasStacks && typeof autonomyMgr !== 'undefined') setInterval(() => autonomyMgr.load(), 120000);
  if (hasPersons && typeof personMgr !== 'undefined') setInterval(() => personMgr.load(), 120000);
  document.getElementById('input').focus();
  const buildImageContextAttachment = (dataUrl) => {
    const contextCfg = typeof getUiComposerContextConfig === 'function'
      ? (getUiComposerContextConfig() || {})
      : {};
    const imageLabel = contextCfg.image_label || 'Изображение';
    return {
      type: 'image',
      content: contextCfg.image_content || `[${imageLabel}]`,
      preview: imageLabel,
      dataUrl,
    };
  };
  // Paste image via Ctrl+V in main textarea → add as context
  document.getElementById('input').addEventListener('paste', (e) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (const item of items) {
      if (item.type.startsWith('image/')) {
        e.preventDefault();
        const blob = item.getAsFile();
        const reader = new FileReader();
        reader.onload = () => {
          addAttachedContext(buildImageContextAttachment(reader.result));
        };
        reader.readAsDataURL(blob);
        return;
      }
    }
  });
  // Paste image via Ctrl+V in paste popover → add as context & close
  document.getElementById('pasteArea').addEventListener('paste', (e) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (const item of items) {
      if (item.type.startsWith('image/')) {
        e.preventDefault();
        const blob = item.getAsFile();
        const reader = new FileReader();
        reader.onload = () => {
          addAttachedContext(buildImageContextAttachment(reader.result));
          closePastePopover();
        };
        reader.readAsDataURL(blob);
        return;
      }
    }
  });
})();
