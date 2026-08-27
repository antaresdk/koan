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
