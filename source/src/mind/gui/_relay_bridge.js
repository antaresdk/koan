// Koan Satellite ↔ Primary HTTP/SSE bridge for the canonical desktop UI.
//
// On the Desktop this file is a no-op — `window.AndroidShell` is absent and
// the original `fetch` / `EventSource` talk to the local `gui_server`
// directly. On the Android Satellite, every `/api/*` HTTP call and every
// `EventSource('/api/events')` is shipped through the Sangha WebSocket
// tunnel to the user's Koan Primary and replayed there. The result is a
// truly identical UI bundle on every device.
//
// The corresponding Kotlin bridge methods live in the satellite WebView host
// (`app.koan.satellite.ui.webui.WebUiScreen`, `WebUiBridge.bridgeFetch`,
// `WebUiBridge.bridgeSseSubscribe`, `WebUiBridge.bridgeSseClose`) and forward
// to `RelayHttpProxy`.
(function () {
    if (!window.AndroidShell || typeof AndroidShell.bridgeFetch !== 'function') {
        return;  // Desktop / browser — leave native fetch/EventSource alone.
    }

    // Verbose tunnel tracing. Every console.* is mirrored to logcat
    // synchronously on the JS thread (WebChromeClient.onConsoleMessage),
    // so per-request/per-keystroke logging adds real input latency. Keep it
    // off by default; flip window.__koanBridgeDebug = true to trace.
    var _dbg = function () {
        if (!window.__koanBridgeDebug) return;
        try { console.log.apply(console, arguments); } catch (e) { }
    };

    _dbg('[KoanRelayBridge] init: AndroidShell present, installing fetch/EventSource overrides');

    // WebView quirk: 100vh and even html { height: 100% } can resolve to 0
    // before the surface size is known. Force html/body to match the actual
    // visual viewport, and re-apply on resize. The virtual keyboard fires a
    // burst of resize events while typing, so coalesce via rAF and skip DOM
    // writes when the size has not actually changed (avoids per-keystroke
    // synchronous reflow that blocks input).
    var _lastVpH = -1, _lastVpW = -1;
    function applyViewportFix() {
        var h = window.innerHeight || document.documentElement.clientHeight || 0;
        var w = window.innerWidth || document.documentElement.clientWidth || 0;
        if (h <= 0) return;
        if (h === _lastVpH && w === _lastVpW) return;
        _lastVpH = h; _lastVpW = w;
        var html = document.documentElement;
        var body = document.body;
        if (html) { html.style.height = h + 'px'; html.style.width = w + 'px'; }
        if (body) { body.style.height = h + 'px'; body.style.width = w + 'px'; }
    }
    var _vpScheduled = false;
    function scheduleViewportFix() {
        if (_vpScheduled) return;
        _vpScheduled = true;
        var run = function () { _vpScheduled = false; applyViewportFix(); };
        if (window.requestAnimationFrame) { window.requestAnimationFrame(run); }
        else { setTimeout(run, 16); }
    }
    applyViewportFix();
    window.addEventListener('resize', scheduleViewportFix);
    window.addEventListener('load', applyViewportFix);
    document.addEventListener('DOMContentLoaded', applyViewportFix);
    setTimeout(applyViewportFix, 50);
    setTimeout(applyViewportFix, 250);
    setTimeout(applyViewportFix, 1000);

    // Loading skeleton — shown while WS connects and first feed/manifest
    // arrives via the tunnel. Removed as soon as #messages has any child
    // (or after a hard 25s safety timeout to avoid getting stuck).
    function installLoadingSkeleton() {
        try {
            if (document.getElementById('koanRelayLoading')) return;
            var msgs = document.getElementById('messages');
            if (!msgs) return;
            var sk = document.createElement('div');
            sk.id = 'koanRelayLoading';
            sk.style.cssText = 'display:flex;flex-direction:column;align-items:center;justify-content:center;' +
                'height:100%;min-height:200px;color:#888;font-size:14px;gap:12px;padding:24px;text-align:center;';
            sk.innerHTML =
                '<div style="width:32px;height:32px;border:3px solid #333;border-top-color:#a78bfa;border-radius:50%;' +
                'animation:koanSpin 1s linear infinite"></div>' +
                '<div>Подключение к Koan…</div>' +
                '<div style="font-size:11px;color:#666">Туннель через Sangha Relay</div>' +
                '<style>@keyframes koanSpin{to{transform:rotate(360deg)}}</style>';
            msgs.appendChild(sk);
        } catch (e) { /* noop */ }
    }
    function removeLoadingSkeleton() {
        var sk = document.getElementById('koanRelayLoading');
        if (sk && sk.parentNode) sk.parentNode.removeChild(sk);
    }
    document.addEventListener('DOMContentLoaded', installLoadingSkeleton);
    setTimeout(installLoadingSkeleton, 100);
    // Watch #messages: as soon as a real feed entry shows up, drop the skeleton.
    var skelObserver = new MutationObserver(function () {
        var msgs = document.getElementById('messages');
        if (!msgs) return;
        var hasReal = false;
        for (var i = 0; i < msgs.children.length; i++) {
            if (msgs.children[i].id !== 'koanRelayLoading') { hasReal = true; break; }
        }
        if (hasReal) removeLoadingSkeleton();
    });
    document.addEventListener('DOMContentLoaded', function () {
        var msgs = document.getElementById('messages');
        if (msgs) skelObserver.observe(msgs, { childList: true });
    });
    setTimeout(removeLoadingSkeleton, 25000); // hard safety

    // Diagnostic dump — only when something looks abnormal (no feed entries
    // for >25s, or pending tunnel calls accumulating). Otherwise silent.
    var startTs = Date.now();
    setInterval(function () {
        try {
            var msgs = document.getElementById('messages');
            var feed = document.querySelectorAll('.feed-entry').length;
            var aliveMs = Date.now() - startTs;
            var stuck = (aliveMs > 25000 && feed === 0);
            var congested = (pending.size >= 5);
            if (!stuck && !congested) return;
            console.log('[KoanRelayBridge] state-dump: feed=' + feed +
                ' pending=' + pending.size + ' sse=' + sseSubs.size +
                ' aliveMs=' + aliveMs + ' winInner=' + window.innerWidth + 'x' + window.innerHeight);
        } catch (e) {
            console.error('[KoanRelayBridge] state-dump error: ' + e);
        }
    }, 5000);

    // Surface all uncaught errors to native logcat (KoanShellJS tag).
    window.addEventListener('error', function (e) {
        try {
            console.error('[onerror] ' + (e.message || '') + ' @ ' +
                (e.filename || '?') + ':' + (e.lineno || 0) + ':' + (e.colno || 0) +
                (e.error && e.error.stack ? '\n' + e.error.stack : ''));
        } catch (_) {}
    });
    window.addEventListener('unhandledrejection', function (e) {
        try {
            var r = e.reason;
            console.error('[unhandledrejection] ' + (r && r.message || String(r)) +
                (r && r.stack ? '\n' + r.stack : ''));
        } catch (_) {}
    });

    var pending = new Map();          // callId -> {resolve, reject}
    var sseSubs = new Map();          // subId  -> {onMessage, onError, onOpen}
    var nextCall = 1;
    var nextSub = 1;

    // ── Offline banner ────────────────────────────────────────────────
    // Tracks consecutive tunnel failures (network errors, 5xx) and shows a
    // dismissible banner once we've seen ≥3 in a row. Hidden as soon as
    // any tunneled call completes successfully (status < 500).
    var consecutiveFails = 0;
    var OFFLINE_THRESHOLD = 3;
    function ensureOfflineBanner() {
        var b = document.getElementById('koanOfflineBanner');
        if (b) return b;
        b = document.createElement('div');
        b.id = 'koanOfflineBanner';
        b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:9999;' +
            'background:#7f1d1d;color:#fff;padding:8px 12px;font-size:12px;' +
            'display:flex;align-items:center;gap:8px;justify-content:center;' +
            'box-shadow:0 2px 8px rgba(0,0,0,.3);font-family:-apple-system,Segoe UI,sans-serif;';
        b.innerHTML =
            '<span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:#fca5a5;animation:koanPulse 1.4s ease-in-out infinite"></span>' +
            '<span id="koanOfflineText">Нет связи с Koan Primary — повтор…</span>' +
            '<style>@keyframes koanPulse{0%,100%{opacity:.4}50%{opacity:1}}</style>';
        if (document.body) document.body.appendChild(b);
        else document.addEventListener('DOMContentLoaded', function () { document.body.appendChild(b); });
        return b;
    }
    function showOfflineBanner() { try { ensureOfflineBanner().style.display = 'flex'; } catch (_) {} }
    function hideOfflineBanner() {
        try {
            var b = document.getElementById('koanOfflineBanner');
            if (b) b.style.display = 'none';
        } catch (_) {}
    }
    function markTunnelSuccess() {
        if (consecutiveFails > 0) {
            consecutiveFails = 0;
            hideOfflineBanner();
        }
    }
    function markTunnelFailure() {
        consecutiveFails++;
        if (consecutiveFails >= OFFLINE_THRESHOLD) showOfflineBanner();
    }

    function newCallId() { return 'rb_' + (Date.now()) + '_' + (nextCall++); }
    function newSubId()  { return 'sb_' + (Date.now()) + '_' + (nextSub++); }

    // Native code calls these to hand back results.
    window.KoanRelayBridge = {
        onFetchResult: function (callId, status, headersJson, bodyB64, error) {
            _dbg('[KoanRelayBridge] onFetchResult callId=' + callId + ' status=' + status + ' bodyLen=' + (bodyB64 ? bodyB64.length : 0) + ' err=' + (error || '-'));
            var entry = pending.get(callId);
            if (!entry) { console.warn('[KoanRelayBridge] no pending entry for ' + callId + ' (current pending=' + Array.from(pending.keys()).join(',') + ')'); return; }
            pending.delete(callId);
            if (error && error !== 'null') { markTunnelFailure(); entry.reject(new Error(error)); return; }
            if (status >= 500) markTunnelFailure(); else markTunnelSuccess();
            entry.resolve({
                status: status,
                headers: JSON.parse(headersJson || '{}'),
                body: bodyB64 || '',
            });
        },
        onSseEvent: function (subId, data) {
            var sub = sseSubs.get(subId);
            if (sub && sub.onMessage) sub.onMessage(data);
        },
        onSseClose: function (subId, reason) {
            var sub = sseSubs.get(subId);
            if (!sub) return;
            sseSubs.delete(subId);
            if (sub.onError) sub.onError(reason || 'closed');
        },
    };

    // ── fetch override ────────────────────────────────────────────────
    var nativeFetch = window.fetch.bind(window);

    function shouldTunnel(url) {
        if (typeof url !== 'string') url = String(url);
        // Only proxy same-origin /api/* paths. Absolute http(s) URLs go native.
        if (/^https?:/.test(url)) return false;
        if (url.indexOf('/api/') === 0) return true;
        // Relative URLs without scheme starting with api/ also count.
        return url.indexOf('api/') === 0;
    }

    function normalizePath(url) {
        var s = typeof url === 'string' ? url : String(url);
        if (s.charAt(0) !== '/') s = '/' + s;
        return s;
    }

    async function tunnelFetch(url, init) {
        init = init || {};
        var method = (init.method || 'GET').toUpperCase();
        var headers = {};
        if (init.headers) {
            if (init.headers instanceof Headers) {
                init.headers.forEach(function (v, k) { headers[k] = v; });
            } else if (Array.isArray(init.headers)) {
                init.headers.forEach(function (pair) { headers[pair[0]] = pair[1]; });
            } else {
                Object.keys(init.headers).forEach(function (k) { headers[k] = init.headers[k]; });
            }
        }
        var bodyB64 = '';
        if (init.body != null) {
            var b = init.body;
            if (typeof b === 'string') {
                bodyB64 = btoa(unescape(encodeURIComponent(b)));
            } else if (b instanceof Blob) {
                b = await b.arrayBuffer();
                bodyB64 = arrayBufferToBase64(b);
            } else if (b instanceof ArrayBuffer) {
                bodyB64 = arrayBufferToBase64(b);
            } else if (b && typeof b.toString === 'function') {
                bodyB64 = btoa(unescape(encodeURIComponent(b.toString())));
            }
        }
        var callId = newCallId();
        var path = normalizePath(url);
        _dbg('[KoanRelayBridge] tunnelFetch ' + method + ' ' + path + ' callId=' + callId);
        var promise = new Promise(function (resolve, reject) {
            pending.set(callId, { resolve: resolve, reject: reject });
        });
        try {
            AndroidShell.bridgeFetch(callId, method, path, JSON.stringify(headers), bodyB64);
        } catch (e) {
            console.error('[KoanRelayBridge] bridgeFetch threw: ' + e);
            pending.delete(callId);
            throw e;
        }
        var result = await promise;
        _dbg('[KoanRelayBridge] tunnelFetch resolved callId=' + callId + ' status=' + result.status);
        var bodyText = result.body ? decodeURIComponent(escape(atob(result.body))) : '';
        return new Response(bodyText, {
            status: result.status,
            headers: result.headers,
        });
    }

    function arrayBufferToBase64(buffer) {
        var binary = '';
        var bytes = new Uint8Array(buffer);
        for (var i = 0; i < bytes.byteLength; i++) binary += String.fromCharCode(bytes[i]);
        return btoa(binary);
    }

    window.fetch = function (input, init) {
        var url = (input && input.url) || input;
        if (shouldTunnel(url)) return tunnelFetch(url, init);
        return nativeFetch(input, init);
    };

    // ── EventSource override ─────────────────────────────────────────
    function TunneledEventSource(url) {
        var self = this;
        self.url = url;
        self.readyState = 0;          // CONNECTING
        self.onopen = null;
        self.onmessage = null;
        self.onerror = null;
        var subId = newSubId();
        self._subId = subId;
        var dataBuffer = '';
        var eventName = 'message';
        var lastId = '';

        function dispatch() {
            if (!dataBuffer) return;
            var ev = new MessageEvent(eventName, { data: dataBuffer.replace(/\n$/, ''), lastEventId: lastId });
            if (eventName === 'message' && self.onmessage) self.onmessage(ev);
            // Fire 'addEventListener' style listeners too:
            var listeners = self._listeners && self._listeners[eventName];
            if (listeners) listeners.forEach(function (cb) { try { cb(ev); } catch (e) { } });
            dataBuffer = '';
            eventName = 'message';
        }

        sseSubs.set(subId, {
            onMessage: function (chunk) {
                self.readyState = 1; // OPEN
                if (self.onopen) { self.onopen({}); self.onopen = null; }
                // chunk may contain multiple lines; SSE spec parsing.
                var lines = chunk.split(/\r?\n/);
                for (var i = 0; i < lines.length; i++) {
                    var line = lines[i];
                    if (line === '') { dispatch(); continue; }
                    if (line.charAt(0) === ':') continue;  // comment
                    var colon = line.indexOf(':');
                    var field = colon >= 0 ? line.substr(0, colon) : line;
                    var value = colon >= 0 ? line.substr(colon + 1).replace(/^\s/, '') : '';
                    if (field === 'data') dataBuffer += value + '\n';
                    else if (field === 'event') eventName = value;
                    else if (field === 'id') lastId = value;
                }
            },
            onError: function (reason) {
                self.readyState = 2; // CLOSED
                if (self.onerror) self.onerror({ message: reason });
            },
        });
        self._listeners = {};
        self.close = function () {
            self.readyState = 2;
            sseSubs.delete(subId);
            try { AndroidShell.bridgeSseClose(subId); } catch (e) { }
        };
        self.addEventListener = function (type, cb) {
            if (!self._listeners[type]) self._listeners[type] = [];
            self._listeners[type].push(cb);
        };
        self.removeEventListener = function (type, cb) {
            if (!self._listeners[type]) return;
            self._listeners[type] = self._listeners[type].filter(function (x) { return x !== cb; });
        };
        AndroidShell.bridgeSseSubscribe(subId, normalizePath(url));
    }
    TunneledEventSource.CONNECTING = 0;
    TunneledEventSource.OPEN = 1;
    TunneledEventSource.CLOSED = 2;

    var nativeES = window.EventSource;
    window.EventSource = function (url, init) {
        if (shouldTunnel(url)) return new TunneledEventSource(url);
        return new nativeES(url, init);
    };
    window.EventSource.CONNECTING = 0;
    window.EventSource.OPEN = 1;
    window.EventSource.CLOSED = 2;
})();
