"""Stack management handlers mixin."""


class StackHandlersMixin:
    """Handlers for /api/stacks/* — stack info, items, toggle, weights, intervals."""

    def _h_stacks(self):
        """GET /api/stacks — полная информация о всех стеках и балансировщике."""
        try:
            bal = self.mind.tools.reflections._balancer
            status = bal.get_status()
            refl = self.mind.tools.reflections
            refl_status = refl.get_status()
            status["current_strategy"] = refl_status.get("current_strategy", {})
            status["research_counters"] = refl_status.get("research_counters", {})
            # Idle power info for GUI controls
            P = refl.idle_power
            N = refl._last_chain_duration
            if P >= 1.0:
                example_pause = 0
            else:
                example_pause = round(N * (1.0 - P) / P, 1) if N > 0 else 0
            status["idle_power"] = round(P, 4)
            status["last_chain_sec"] = round(N, 1)
            status["last_pause_sec"] = example_pause
            self._json(status)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_stack_items(self, path):
        """GET /api/stacks/<mode>/items — элементы конкретного стека."""
        try:
            parts = path.strip("/").split("/")
            # /api/stacks/<mode>/items → ['api', 'stacks', '<mode>', 'items']
            if len(parts) < 4:
                return self._json({"error": "Invalid path"}, 400)
            mode = parts[2]
            bal = self.mind.tools.reflections._balancer
            stack = bal.get(mode)
            if not stack:
                return self._json({"error": f"Stack '{mode}' not found"}, 404)
            if not stack.has_items:
                return self._json({"items": [], "summary": {},
                                   "message": "Stack has no item queue"})
            items = stack.list_items()
            summary = stack.summary()
            self._json({"items": items, "summary": summary,
                        "mode": mode, "title": stack.title,
                        "icon": stack.icon})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_stack_item_update(self):
        """POST /api/stacks/item/update — обновить элемент в стеке."""
        try:
            body = self._body()
            mode = body.get("mode")
            item_id = body.get("id")
            if not mode or not item_id:
                return self._json({"error": "mode and id required"}, 400)
            bal = self.mind.tools.reflections._balancer
            stack = bal.get(mode)
            if not stack or not stack.has_items:
                return self._json({"error": f"Stack '{mode}' not found or has no items"}, 404)
            result = stack.update(
                int(item_id),
                title=body.get("title"),
                description=body.get("description"),
                priority=body.get("priority"),
                status=body.get("status"),
            )
            if result:
                self._json({"ok": True, "item": result})
            else:
                self._json({"error": f"Item #{item_id} not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_stack_item_delete(self):
        """POST /api/stacks/item/delete — удалить элемент из стека."""
        try:
            body = self._body()
            mode = body.get("mode")
            item_id = body.get("id")
            if not mode or not item_id:
                return self._json({"error": "mode and id required"}, 400)
            bal = self.mind.tools.reflections._balancer
            stack = bal.get(mode)
            if not stack or not stack.has_items:
                return self._json({"error": f"Stack '{mode}' not found or has no items"}, 404)
            ok = stack.remove(int(item_id))
            if ok:
                self._json({"ok": True})
            else:
                self._json({"error": f"Item #{item_id} not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_stack_toggle(self):
        """POST /api/stacks/toggle — включить/выключить стек."""
        try:
            body = self._body()
            mode = body.get("mode")
            if not mode:
                return self._json({"error": "mode required"}, 400)
            bal = self.mind.tools.reflections._balancer
            stack = bal.get(mode)
            if not stack:
                return self._json({"error": f"Stack '{mode}' not found"}, 404)
            enabled = body.get("enabled")
            if enabled is not None:
                stack.enabled = bool(enabled)
            else:
                stack.enabled = not stack.enabled
            bal.save()
            self._json({"ok": True, "mode": mode, "enabled": stack.enabled})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_stack_weights(self):
        """POST /api/stacks/weights — обновить веса стеков."""
        try:
            body = self._body()
            new_weights = body.get("weights")
            if not new_weights or not isinstance(new_weights, dict):
                return self._json({"error": "weights dict required"}, 400)
            bal = self.mind.tools.reflections._balancer
            bal.set_weights(new_weights)
            bal.reason = "manual (GUI)"
            bal.save()
            self._json({"ok": True, "weights": bal.weights})
        except ValueError as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_stack_interval(self):
        """POST /api/stacks/interval — обновить интервал и/или min_seconds стека."""
        try:
            body = self._body()
            mode = body.get("mode")
            if not mode:
                return self._json({"error": "mode required"}, 400)
            bal = self.mind.tools.reflections._balancer
            stack = bal.get(mode)
            if not stack:
                return self._json({"error": f"Stack '{mode}' not found"}, 404)

            changed = False
            interval = body.get("interval")
            if interval is not None:
                interval = int(interval)
                if interval < 0:
                    return self._json({"error": "interval must be >= 0"}, 400)
                stack.interval = interval
                stack.type = "periodic" if interval > 0 else "weighted"
                changed = True

            min_seconds = body.get("min_seconds")
            if min_seconds is not None:
                min_seconds = float(min_seconds)
                if min_seconds < 0:
                    return self._json({"error": "min_seconds must be >= 0"}, 400)
                stack.min_seconds = min_seconds
                changed = True

            if not changed:
                return self._json({"error": "interval or min_seconds required"}, 400)

            bal.save()
            self._json({
                "ok": True, "mode": mode,
                "interval": stack.interval,
                "min_seconds": stack.min_seconds,
                "type": stack.type,
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)
