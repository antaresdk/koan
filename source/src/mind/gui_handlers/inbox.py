"""Inbox HTTP handlers."""
from __future__ import annotations

from inbox_projection import build_inbox_feed


class InboxHandlersMixin:
    def _h_inbox_feed(self):
        try:
            review_manager = getattr(getattr(self.mind, "tools", None), "review_manager", None)
            if review_manager is None:
                self._json({"success": False, "error": "review_manager unavailable"}, 500)
                return
            result = review_manager.list_user_requests()
            items = result.get("items", []) if isinstance(result, dict) else []
            self._json(build_inbox_feed(items))
        except Exception as exc:
            self._json({"success": False, "error": str(exc)}, 500)