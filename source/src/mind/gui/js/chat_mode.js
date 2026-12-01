// ═══════════════════════════════════════════════════
//  Chat mode: the feed stream or focus on the conversation (chat_pipeline.py)
// ═══════════════════════════════════════════════════
//  feed  — Koan sees the feed shortened, in time order, and keeps the last exchange whole
//  focus — only the conversation with the person

const CHAT_MODE_LABELS = { feed: 'Фид', focus: 'Концентрация' };
const CHAT_MODE_TITLES = {
  feed: 'Режим «фид»: Koan видит в чате сжатую ленту всего, что делал, и держит последний разговор. '
    + 'Нажмите — только разговор.',
  focus: 'Режим «концентрация»: в контексте только разговор с вами. Нажмите — разговор в потоке ленты.',
};
let _chatMode = 'feed';

function _renderChatMode() {
  const button = document.getElementById('chatModeBtn');
  if (!button) return;
  button.textContent = CHAT_MODE_LABELS[_chatMode] || _chatMode;
  button.title = CHAT_MODE_TITLES[_chatMode] || '';
  button.classList.toggle('active', _chatMode === 'feed');
}

async function _chatModeCall(body) {
  try {
    const response = await fetch('/api/chat/mode', body ? {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    } : undefined);
    const data = await response.json();
    if (data.mode) _chatMode = data.mode;
  } catch (error) {
    console.warn('chat mode', error);
  }
  _renderChatMode();
}

function toggleChatMode() {
  return _chatModeCall({ mode: _chatMode === 'feed' ? 'focus' : 'feed' });
}

document.addEventListener('DOMContentLoaded', () => _chatModeCall(null));
