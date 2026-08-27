"""Conversations handlers mixin — save/load/delete chat history."""

import json
import uuid
from datetime import datetime
from pathlib import Path


class ConversationsHandlersMixin:
    """Handlers for /api/conversations/* — conversation persistence."""

    @property
    def _conv_dir(self):
        d = Path(self.mind.tools.data_root) / "_conversations"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _h_conversations_list(self):
        """Список сохранённых диалогов."""
        convs = []
        for fp in sorted(self._conv_dir.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True):
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                convs.append({
                    "id": fp.stem,
                    "title": data.get("title", "Без названия"),
                    "date": data.get("date", ""),
                    "messages_count": len(data.get("messages", [])),
                    "mode": data.get("mode", "chat"),
                })
            except Exception:
                pass
        self._json({"conversations": convs})

    def _h_conv_save(self):
        """Сохранить диалог."""
        body = self._body()
        conv_id = body.get("id") or str(uuid.uuid4())[:8]
        title = body.get("title", "Без названия")
        messages = body.get("messages", [])
        mode = body.get("mode", "chat")

        data = {
            "id": conv_id,
            "title": title,
            "date": datetime.now().isoformat(),
            "mode": mode,
            "messages": messages,
        }
        fp = self._conv_dir / f"{conv_id}.json"
        fp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self._json({"ok": True, "id": conv_id})

    def _h_conv_load(self):
        """Загрузить диалог."""
        body = self._body()
        conv_id = body.get("id", "")
        fp = self._conv_dir / f"{conv_id}.json"
        if not fp.exists():
            return self._json({"error": "Диалог не найден"}, 404)
        data = json.loads(fp.read_text(encoding="utf-8"))
        self._json(data)

    def _h_conv_delete(self):
        """Удалить диалог."""
        body = self._body()
        conv_id = body.get("id", "")
        fp = self._conv_dir / f"{conv_id}.json"
        if fp.exists():
            fp.unlink()
        self._json({"ok": True})
