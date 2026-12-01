// ═══════════════════════════════════════════════════
//  Session token for LAN access (ARCH-1533 / T-1538)
// ═══════════════════════════════════════════════════
//
// On the loopback (the usual case) gui_server never asks for a token and this
// block is a no-op. When the owner started Koan with --allow-lan, the first
// page load on another device carries `?token=…`; it is moved out of the URL
// into sessionStorage (dies with the tab, survives reload) and sent as
// `Authorization: Bearer <token>` with every same-origin fetch to /api/*.
// EventSource cannot carry headers, so events.js appends `?token=` instead.
(function () {
  var KEY = 'koan_session_token';
  function _read() { try { return sessionStorage.getItem(KEY) || ''; } catch (e) { return ''; } }
  function _store(v) { try { if (v) sessionStorage.setItem(KEY, v); else sessionStorage.removeItem(KEY); } catch (e) { } }

  try {
    var url = new URL(window.location.href);
    var fromUrl = url.searchParams.get('token');
    if (fromUrl) {
      _store(fromUrl);
      url.searchParams.delete('token');
      if (window.history && typeof history.replaceState === 'function') {
        history.replaceState(null, '', url.pathname + (url.search || '') + (url.hash || ''));
      }
    }
  } catch (e) { }

  window.koanSessionToken = function () { return _read(); };
  window.koanSetSessionToken = function (v) { _store(v); };
  // Append ?token=… for transports that cannot carry headers (EventSource).
  window.koanApiUrlWithToken = function (path) {
    var t = _read();
    if (!t) return path;
    return path + (path.indexOf('?') >= 0 ? '&' : '?') + 'token=' + encodeURIComponent(t);
  };

  function _isApiPath(input) {
    try {
      var raw = typeof input === 'string' ? input : (input && input.url) || '';
      var u = new URL(raw, window.location.href);
      return u.origin === window.location.origin && u.pathname.indexOf('/api/') === 0;
    } catch (e) { return false; }
  }

  var _asked = false;
  function _askOnce() {
    // 403 on the LAN with no token stored: one prompt, then reload with it.
    if (_asked || _read()) return;
    _asked = true;
    var v = '';
    try { v = window.prompt('Koan: введите токен сессии из консоли Primary (--allow-lan)') || ''; } catch (e) { }
    v = v.trim();
    if (v) { _store(v); try { window.location.reload(); } catch (e) { } }
  }

  if (typeof window.fetch === 'function') {
    var _fetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
      var t = _read();
      if (t && _isApiPath(input)) {
        init = init ? Object.assign({}, init) : {};
        var h = new Headers(init.headers || (input instanceof Request ? input.headers : undefined));
        if (!h.has('Authorization')) h.set('Authorization', 'Bearer ' + t);
        init.headers = h;
      }
      var p = _fetch(input, init);
      if (!t) {
        p.then(function (r) { try { if (r && r.status === 403 && _isApiPath(input)) _askOnce(); } catch (e) { } }, function () { });
      }
      return p;
    };
  }
})();

// ═══════════════════════════════════════════════════
//  State
// ═══════════════════════════════════════════════════
let streaming = false;
let abortCtrl = null;
let eventSource = null;
let autoScrollEnabled = true;
const feed = { items: [], loading: false, hasMore: true, selectedIds: new Set() };
let _attachedCtx = []; // [{id, type:'text'|'image', content, preview, dataUrl?}]
let _ctxIdCounter = 0;
// Channel view mode: non-null when a channel/subchannel is open (feed is hidden)
let _activeChannelKey = null;
// true when the active channel allows sending messages
let _activeChannelCanSend = false;
