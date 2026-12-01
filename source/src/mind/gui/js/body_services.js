// Header buttons: eyes recording and resource-graph assembly (owner's word 2026-11-12).
// Each button turns its service on and, in the same place, off. Server: /api/body/services.

const BODY_SERVICES_POLL_MS = 5000;
let _bodyServicesTimer = null;
let _bodyServicesBusy = {eyes: false, assembly: false};
let _bodyServicesState = null;

function _bodyServicesText() {
  const shell = (typeof getUiChromeConfig === 'function' && getUiChromeConfig('shell')) || {};
  return shell.body_services || {};
}

function _bodyServiceView(name, service, text) {
  if (name === 'eyes') {
    const pending = service.pending;
    const on = service.on === true;
    return {
      on,
      pending: Boolean(pending),
      tone: service.error ? 'error' : pending ? 'pending' : on ? 'on' : 'off',
      title: pending === 'starting' ? text.eyes_starting
        : pending === 'stopping' ? text.eyes_stopping
        : on ? text.eyes_stop : text.eyes_start,
      detail: service.error || service.state || '',
    };
  }
  const on = service.on === true;
  const last = service.last || {};
  const statuses = text.assembly_status || {};
  const status = last.status === 'waiting' ? last.reason || last.status : last.status;
  const detail = service.running ? (text.assembly_pass || '')
    : (statuses[status] || statuses[last.status] || last.status || '');
  return {
    on,
    pending: false,
    tone: service.error ? 'error' : on && service.running ? 'pending' : on ? 'on' : 'off',
    title: on ? text.assembly_stop : text.assembly_start,
    detail: service.error || detail,
  };
}

function renderBodyServices(state) {
  const host = document.getElementById('headerBodyServices');
  if (!host || !state) return;
  const text = _bodyServicesText();
  host.setAttribute('aria-label', text.label || '');
  for (const [name, id] of [['eyes', 'headerEyesButton'], ['assembly', 'headerAssemblyButton']]) {
    const button = document.getElementById(id);
    const service = state[name];
    if (!button || !service) continue;
    const view = _bodyServiceView(name, service, text);
    button.querySelector('.header-service-label').textContent = text[name] || '';
    button.dataset.tone = view.tone;
    button.setAttribute('aria-pressed', view.on ? 'true' : 'false');
    button.disabled = view.pending || _bodyServicesBusy[name];
    button.title = view.detail ? `${view.title || ''} · ${view.detail}` : (view.title || '');
    button.setAttribute('aria-label', button.title);
  }
  host.hidden = false;
}

async function refreshBodyServices() {
  try {
    const response = await fetch('/api/body/services');
    if (!response.ok) return;
    _bodyServicesState = await response.json();
    renderBodyServices(_bodyServicesState);
    window.resourceGraphWorkbench?.refreshAssemblyStatus();
  } catch (error) {
    // The header keeps the last known state; the next poll tries again.
  }
}

async function toggleBodyService(name) {
  const service = _bodyServicesState && _bodyServicesState[name];
  if (!service || _bodyServicesBusy[name]) return;
  const action = service.on === true ? 'stop' : 'start';
  _bodyServicesBusy[name] = true;
  renderBodyServices(_bodyServicesState);
  try {
    const response = await fetch(`/api/body/services/${name}`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action}),
    });
    const result = await response.json().catch(() => null);
    if (!response.ok && response.status !== 409) throw new Error(String(response.status));
    if (result && result.eyes) _bodyServicesState = result;
  } catch (error) {
    if (typeof showToast === 'function') showToast(_bodyServicesText().error || '', 'error');
  } finally {
    _bodyServicesBusy[name] = false;
    renderBodyServices(_bodyServicesState);
    window.resourceGraphWorkbench?.refreshAssemblyStatus();
    _scheduleBodyServices(1000);
  }
}

function _scheduleBodyServices(delay) {
  clearTimeout(_bodyServicesTimer);
  _bodyServicesTimer = setTimeout(async () => {
    if (!document.hidden) await refreshBodyServices();
    _scheduleBodyServices(BODY_SERVICES_POLL_MS);
  }, delay);
}

document.addEventListener('visibilitychange', () => {
  if (!document.hidden) _scheduleBodyServices(0);
});
_scheduleBodyServices(0);
