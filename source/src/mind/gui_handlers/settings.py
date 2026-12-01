"""Settings handlers mixin — balance, power, agent style, language, models.

Все системные уведомления отсюда идут через toast-канал (notifier.notify_user),
не через фид. См. docs/architecture/unified_llm_action_pipeline.md.
"""

from llm_provider import EMBED_KEY_CLOUD, cloud_key_service, resolve_cloud_api_key
from notifier import notify_user


# Chain source constant (same as in gui_server.py)
_CHAIN_USER = {"type": "user", "id": None, "title": "Пользователь"}


def _vector_config_view(config):
    """Настройки эмбеддингов для браузера: признак ключа вместо значения."""
    return {
        "embed_provider": config.get("embed_provider", "ollama"),
        "embed_model": config.get("embed_model", "nomic-embed-text"),
        "embed_base_url": config.get("embed_base_url", ""),
        "embed_api_key_set": bool(_embed_api_key(config)),
    }


def _embed_api_key(config):
    return resolve_cloud_api_key(EMBED_KEY_CLOUD, config.get("embed_api_key", ""))


def _graph_model_status_view(status):
    """Allowlist public state; identity, internal revisions and secrets stay local."""
    consent = status.get("consent", "unknown")
    return {"identity_available": True,
            "consent": consent if consent in ("unknown", "granted", "denied", "revoked") else "unknown",
            "enabled": status.get("enabled") is True,
            "probe": "model_not_checked"}


class SettingsHandlersMixin:
    """Handlers for balance/power/agent_style/language/mode_models/ollama/profiles."""

    def _h_graph_model_policy_get(self):
        """GET /api/graph_model_policy — local consent, never model credentials."""
        from recording_format.device_identity import (
            get_trusted_device_context, validate_trusted_device_context,
        )
        context = get_trusted_device_context()
        if not validate_trusted_device_context(context):
            return self._json({"identity_available": False, "consent": "unknown",
                               "enabled": False, "probe": "not_run"})
        try:
            from mind.graph_model_policy import GraphModelState
            from pathlib import Path
            state_path = Path(self.mind.tools.data_root) / "_graph_model_state.sqlite3"
            status = GraphModelState(state_path).status(context.device_id)
            self._json(_graph_model_status_view(status))
        except Exception:
            self._json({"error": "graph_model_state_unavailable"}, 503)

    def _h_graph_model_policy_set(self):
        """POST one explicit action, bound to OS identity, never browser identity."""
        from recording_format.device_identity import (
            get_trusted_device_context, validate_trusted_device_context,
        )
        try:
            body = self._body()
        except Exception:
            return self._json({"error": "invalid_graph_model_action"}, 400)
        consent_action = (type(body) is dict and set(body) == {"consent"}
                          and body["consent"] in ("granted", "denied", "revoked"))
        switch_action = (type(body) is dict and set(body) == {"enabled"}
                         and type(body["enabled"]) is bool)
        if not (consent_action or switch_action):
            return self._json({"error": "invalid_graph_model_action"}, 400)
        context = get_trusted_device_context()
        if not validate_trusted_device_context(context):
            return self._json({"error": "device_identity_unavailable"}, 409)
        try:
            from mind.graph_model_policy import GraphModelState
            from pathlib import Path
            state_path = Path(self.mind.tools.data_root) / "_graph_model_state.sqlite3"
            state = GraphModelState(state_path)
            if consent_action:
                state.set_consent(context.device_id, body["consent"], provenance="settings")
            else:
                state.set_enabled(context.device_id, body["enabled"])
            self._json(_graph_model_status_view(state.status(context.device_id)))
        except Exception:
            self._json({"error": "graph_model_state_unavailable"}, 503)

    def _h_balance_get(self):
        """GET /api/balance — текущие настройки балансировщика."""
        bal = self.mind.tools.reflections._balancer
        self._json({
            "weights": bal.weights,
            "queue_order": bal.queue_order,
            "reason": bal.reason,
        })

    def _h_balance_set(self):
        """POST /api/balance — внешняя настройка балансировщика.

        Принимает JSON: { weights?: {mode: float, ...}, queue_order?: [mode, ...] }
        Валидирует, применяет и персистит в _balance.json.
        """
        try:
            body = self._body()
            r = self.mind.tools.reflections
            bal = r._balancer
            changed = False

            # Применяем веса, если переданы
            new_w = body.get("weights")
            if new_w and isinstance(new_w, dict):
                try:
                    bal.set_weights(new_w)
                    changed = True
                except ValueError as e:
                    self._json({"error": str(e)}, 400)
                    return

            # Применяем порядок очередей, если передан
            new_order = body.get("queue_order")
            if new_order and isinstance(new_order, list):
                try:
                    bal.set_order(new_order)
                    changed = True
                except ValueError as e:
                    self._json({"error": str(e)}, 400)
                    return

            if changed:
                bal.reason = "manual (API)"
                bal.save()

                # Toast-всплывашка вместо карточки в фиде
                w_str = ", ".join(f"{k}={v:.0%}" for k, v in bal.weights.items())
                notify_user(
                    "success",
                    "⚖ Баланс настроен вручную",
                    f"Веса: {w_str}\nПорядок: {', '.join(bal.queue_order)}",
                )

            self._json({
                "ok": True,
                "changed": changed,
                "weights": bal.weights,
                "queue_order": bal.queue_order,
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: Feature flags (autonomy / perception / infra) ──

    def _h_feature_flags_get(self):
        """GET /api/feature_flags — список autonomy-флагов с метаданными.

        Возвращает: [{key, label, description, category, enabled, default}, ...]
        Метаданные берутся из feature_flags.FLAG_REGISTRY, текущие значения —
        из FeatureFlags.get(). Это даёт балансировщику в GUI единый источник
        правды о том, какие фоновые контуры обработки сейчас активны.
        """
        try:
            from feature_flags import FLAG_REGISTRY
            flags = self.mind.feature_flags
            items = []
            for entry in FLAG_REGISTRY:
                key = entry["key"]
                default = entry.get("default", "false") == "true"
                items.append({
                    "key": key,
                    "label": entry.get("label", key),
                    "description": entry.get("description", ""),
                    "category": entry.get("category", "other"),
                    "default": default,
                    "enabled": flags.get(key, default),
                })
            self._json({"flags": items})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_feature_flags_set(self):
        """POST /api/feature_flags — переключить один autonomy-флаг.

        Body: {"key": "enable_world_autonomy", "enabled": true}
        Только зарегистрированные ключи (FLAG_REGISTRY) допускаются —
        предотвращает запись произвольных строк через публичное API.
        """
        try:
            from feature_flags import FLAG_REGISTRY
            body = self._body() or {}
            key = str(body.get("key", "")).strip()
            value = bool(body.get("enabled", False))
            if not key:
                self._json({"error": "key required"}, 400)
                return
            allowed = {entry["key"] for entry in FLAG_REGISTRY}
            if key not in allowed:
                self._json({"error": f"unknown flag: {key}"}, 400)
                return
            self.mind.feature_flags.set(key, value)
            self._json({"ok": True, "key": key, "enabled": value})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: Power (мощность idle-режима) ──

    def _h_power_get(self):
        """GET /api/power — текущая мощность idle.

        P=1.0 — макс скорость (без пауз), P=0.1 — 10% мощности.
        Формула: после цепочки N сек — простой N*(1-P)/P сек.
        """
        r = self.mind.tools.reflections
        P = r.idle_power
        N = r._last_chain_duration
        # Пример паузы для текущего N
        if P >= 1.0:
            example_pause = 0
        else:
            example_pause = round(N * (1.0 - P) / P, 1) if N > 0 else 0
        self._json({
            "power": round(P, 4),
            "power_pct": f"{P:.0%}",
            "last_chain_sec": round(N, 1),
            "last_pause_sec": example_pause,
            "formula": "pause = N * (1-P) / P",
            "examples": {
                "P=1.0": "пауза 0с (макс скорость)",
                "P=0.5": f"пауза {round(N * 1, 1) if N else '=N'}с",
                "P=0.1": f"пауза {round(N * 9, 1) if N else '=9N'}с",
                "P=0.01": f"пауза {round(N * 99, 1) if N else '=99N'}с",
            }
        })

    def _h_power_set(self):
        """POST /api/power — установить мощность idle.

        JSON: { "power": 0.1 }  — значение от 0.01 до 1.0.
        """
        try:
            body = self._body()
            power = body.get("power")
            if power is None:
                self._json({"error": "missing 'power' field"}, 400)
                return
            power = float(power)
            if not (0.01 <= power <= 1.0):
                self._json({"error": "power must be 0.01..1.0"}, 400)
                return

            r = self.mind.tools.reflections
            old_power = r.idle_power
            r.set_idle_power(power)

            # Toast-всплывашка вместо карточки в фиде
            notify_user(
                "info",
                f"⚡ Мощность: {old_power:.0%} → {power:.0%}",
                f"Пауза: N×{(1-power)/power:.1f}",
            )

            self._json({
                "ok": True,
                "old_power": round(old_power, 4),
                "power": round(power, 4),
                "power_pct": f"{power:.0%}",
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: Agent Style (стиль выполнения задач) ──

    def _h_agent_style_get(self):
        """GET /api/agent_style — текущий стиль агента.

        Стили:
        - focused:  действие важнее чтения, reading-tools отключены
        - balanced: умеренный (default), мягкий лимит на чтение
        - research: без ограничений, акцент на изучение
        """
        r = self.mind.tools.reflections
        style = r._balancer.agent_style
        descriptions = {
            "focused": "🎯 Действие важнее чтения. Reading-tools отключены. Макс эффективность.",
            "balanced": "⚖ Умеренный. Мягкий лимит на чтение после 4 вызовов.",
            "research": "📚 Глубокое изучение. Все инструменты доступны без ограничений.",
        }
        self._json({
            "style": style,
            "description": descriptions.get(style, ""),
            "available": ["focused", "balanced", "research"],
            "descriptions": descriptions,
        })

    def _h_agent_style_set(self):
        """POST /api/agent_style — установить стиль агента.

        JSON: { "style": "focused" }
        Допустимые: focused, balanced, research.
        """
        try:
            body = self._body()
            style = (body.get("style") or "").strip().lower()
            valid = ("focused", "balanced", "research")
            if style not in valid:
                return self._json({
                    "error": f"Invalid style '{style}'. Valid: {', '.join(valid)}"
                }, 400)

            r = self.mind.tools.reflections
            old_style = r._balancer.agent_style
            r._balancer.agent_style = style
            r._balancer.save()

            # Toast-всплывашка вместо карточки в фиде
            style_icons = {"focused": "🎯", "balanced": "⚖", "research": "📚"}
            notify_user(
                "info",
                f"{style_icons.get(style, '')} Стиль агента: {old_style} → {style}",
                "",
            )

            from logger import log
            log.ok("gui", f"Agent style: {old_style} → {style}")
            self._json({
                "ok": True,
                "old_style": old_style,
                "style": style,
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: Response Language ──

    def _h_language_set(self):
        """POST /api/language — set UI locale and response language.

        JSON: { "language": "ru" } — code en/ru/zh/ar (legacy names also accepted).
        """
        try:
            from ui_language import (
                UI_LANGUAGE_CODES,
                apply_ui_language,
                parse_ui_language_request,
                prompt_name_for_code,
            )

            body = self._body()
            lang = (body.get("language") or "").strip()
            if not lang:
                return self._json({"error": "language is required"}, 400)
            if parse_ui_language_request(lang) is None:
                return self._json(
                    {
                        "error": (
                            "unsupported language; use one of: "
                            + ", ".join(UI_LANGUAGE_CODES)
                        )
                    },
                    400,
                )

            old_code, new_code = apply_ui_language(self.mind.config, lang)
            self.mind._save_config()

            sync_result = None
            try:
                from relay_sync_locale import publish_ui_locale_to_relay

                sync_result = publish_ui_locale_to_relay(self.mind, new_code)
            except Exception:
                sync_result = {"ok": False, "skipped": True, "reason": "publish_failed"}

            from logger import log
            log.ok(
                "gui",
                f"UI language: {old_code} → {new_code} "
                f"(prompt={prompt_name_for_code(new_code)})",
            )
            self._json({
                "ok": True,
                "old_language": old_code,
                "language": new_code,
                "ui_language": new_code,
                "response_language": prompt_name_for_code(new_code),
                "relay_locale_sync": sync_result,
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: Mode Models (двухмодельная структура) ──

    def _h_modes_list(self):
        """GET /api/modes/list — каталог assignable-режимов для UI.

        Единый источник правды — ``ASSIGNABLE_MODES`` в
        ``reflections.mode_registry``. Добавление нового режима там →
        дропдаун в UI и валидация в бэкенде обновляются автоматически.
        """
        try:
            from reflections.mode_registry import mode_catalog
            catalog = mode_catalog()
            self._json({
                "success": True,
                "modes": catalog,
                "count": len(catalog),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_mode_models_get(self):
        """GET /api/mode_models — карта mode → profile для фонового движка.

        Каждый режим (reflect, task, review, ...) может использовать свою модель.
        Если mode отсутствует в карте — используется дефолтная (текущая) модель.
        """
        try:
            def _bool_attr(obj, name: str, default: bool) -> bool:
                value = getattr(obj, name, default)
                return value if isinstance(value, bool) else default

            def _int_attr(obj, name: str, default: int) -> int:
                value = getattr(obj, name, default)
                return value if isinstance(value, int) and not isinstance(value, bool) else default

            r = self.mind.tools.reflections
            mm = r.mode_models
            profiles = self.mind.config.get("model_profiles", {})
            default_model = r._default_ollama_model or self.mind.model

            from reflections.mode_registry import ASSIGNABLE_MODES, group_for_mode
            from mind.graph_model_policy import dev_model_options
            all_modes = [m.id for m in ASSIGNABLE_MODES]
            group_models = r._balancer.group_models
            detailed = {}
            for m in all_modes:
                profile_key = mm.get(m, "")
                # Compute effective model after Φ6 3-tier resolution
                effective = r._balancer.resolve_model(m, global_default=default_model)
                eff_source = "default"
                if profile_key:
                    eff_source = "per_action"
                else:
                    grp = group_for_mode(m)
                    if grp and group_models.get(grp):
                        eff_source = f"group:{grp}"
                if profile_key and profile_key in profiles:
                    p = profiles[profile_key]
                    detailed[m] = {
                        "profile": profile_key,
                        "model": p.get("model", profile_key),
                        "provider": p.get("provider", "ollama"),
                        "effective_model": effective,
                        "effective_source": eff_source,
                        "group": group_for_mode(m),
                    }
                else:
                    detailed[m] = {
                        "profile": "",
                        "model": default_model,
                        "provider": "default",
                        "effective_model": effective,
                        "effective_source": eff_source,
                        "group": group_for_mode(m),
                    }

            self._json({
                "mode_models": mm,
                "group_models": group_models,
                "default_model": default_model,
                "modes": detailed,
                "available_profiles": list(profiles.keys()),
                "mode_models_locked": _bool_attr(r._balancer, "mode_models_locked", False),
                "auto_rebalance": _bool_attr(r._balancer, "auto_rebalance", True),
                "show_resource_learn_activity": _bool_attr(
                    r._balancer, "show_resource_learn_activity", True),
                "show_developer_tools": _bool_attr(
                    r._balancer, "show_developer_tools", False),
                "graph_recognition_dev_model": getattr(
                    r._balancer, "graph_recognition_dev_model", "settings"),
                "graph_recognition_dev_model_options": dev_model_options(
                    getattr(r, "_base_config", None) or self.mind.config),
                "copilot_modes": r.copilot_modes if isinstance(r.copilot_modes, dict) else {},
                "copilot_auto_bridge": _bool_attr(r, "copilot_auto_bridge", False),
                "copilot_auto_bridge_cooldown": _int_attr(
                    r._balancer, "copilot_auto_bridge_cooldown", 120),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ─── Action groups (Φ6: consciousness/subconscious) ───

    def _h_action_groups_get(self):
        """GET /api/action_groups — каталог групп + текущие group_models.

        Возвращает:
          - groups: {group_name: [list of mode_ids]}
          - group_models: {group_name: profile_key or "pool:name"}
          - available_profiles: [profile_keys]
          - default_model: текущий глобальный дефолт
        """
        try:
            r = self.mind.tools.reflections
            from reflections.mode_registry import action_groups_catalog
            catalog = action_groups_catalog()
            profiles = self.mind.config.get("model_profiles", {})
            default_model = r._default_ollama_model or self.mind.model
            self._json({
                "groups": catalog,
                "group_models": dict(r._balancer.group_models),
                "available_profiles": list(profiles.keys()),
                "default_model": default_model,
                "available_pools": list(r._balancer.model_pools.keys()),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_group_models_set(self):
        """POST /api/group_models — установить group-level дефолтные модели.

        JSON: {"group_models": {"consciousness": "profile_key",
                "subconscious": "pool:cloud_fast"}}

        Пустая строка/null для группы = удалить group default
        (возврат к глобальному дефолту для режимов этой группы,
        у которых нет per-action override).
        """
        try:
            body = self._body()
            r = self.mind.tools.reflections

            gm = body.get("group_models")
            if not isinstance(gm, dict):
                self._json({"error": "invalid 'group_models' dict"}, 400)
                return

            old_gm = dict(r._balancer.group_models)
            r.set_group_models(gm)
            new_gm = dict(r._balancer.group_models)

            if old_gm != new_gm:
                changes = []
                for grp in sorted(set(list(old_gm.keys()) + list(new_gm.keys()))):
                    old_v = old_gm.get(grp, "default")
                    new_v = new_gm.get(grp, "default")
                    if old_v != new_v:
                        changes.append(f"{grp}: {old_v} → {new_v}")
                if changes:
                    notify_user(
                        "success",
                        "🧩 Модели групп обновлены",
                        "\n".join(changes),
                    )

            self._json({
                "ok": True,
                "group_models": new_gm,
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_mode_models_set(self):
        """POST /api/mode_models — установить карту mode → profile.

        JSON: { "mode_models": {"task": "deepseek-v32", "reflect": "gpt-oss:20b"} }
        Пустая строка или null = дефолтная модель для этого режима.

        Доп. поля (optional):
          "mode_models_locked": true/false  — заблокировать карту от авто-изменений
          "auto_rebalance": true/false      — вкл/выкл авто-ребаланс
                    "show_resource_learn_activity": true/false — видимость resource_learn в task/feed UI
          "copilot_modes": {"task": true, "review": true}  — маршрутизация через Copilot
        """
        try:
            body = self._body()
            r = self.mind.tools.reflections

            if "mode_models" in body and body["mode_models"] is not None and not isinstance(body["mode_models"], dict):
                return self._json({"error": "invalid 'mode_models' dict"}, 400)

            if "graph_recognition_dev_model" in body:
                choice = body["graph_recognition_dev_model"]
                from mind.graph_model_policy import dev_model_options
                options = dev_model_options(getattr(r, "_base_config", None) or self.mind.config)
                if type(choice) is not str or choice not in options:
                    return self._json({"error": "invalid_graph_recognition_dev_model"}, 400)
                developer_enabled = getattr(r._balancer, "show_developer_tools", False) is True
                enabling_now = body.get("show_developer_tools") is True
                if not (developer_enabled or enabling_now):
                    return self._json({"error": "developer_tools_required"}, 403)

            # Обработка флагов (mode_models_locked, auto_rebalance)
            changed_flags = []
            if isinstance(body.get("mode_models_locked"), bool):
                old_lock = r._balancer.mode_models_locked
                r._balancer.mode_models_locked = body["mode_models_locked"]
                if old_lock != body["mode_models_locked"]:
                    changed_flags.append(
                        f"mode_models_locked: {old_lock} → {body['mode_models_locked']}")
            if isinstance(body.get("auto_rebalance"), bool):
                old_ar = r._balancer.auto_rebalance
                r._balancer.auto_rebalance = body["auto_rebalance"]
                if old_ar != body["auto_rebalance"]:
                    changed_flags.append(
                        f"auto_rebalance: {old_ar} → {body['auto_rebalance']}")
            if isinstance(body.get("show_resource_learn_activity"), bool):
                old_visibility = getattr(r._balancer, "show_resource_learn_activity", True)
                r._balancer.show_resource_learn_activity = body["show_resource_learn_activity"]
                if old_visibility != body["show_resource_learn_activity"]:
                    changed_flags.append(
                        "show_resource_learn_activity: "
                        f"{old_visibility} → {body['show_resource_learn_activity']}"
                    )
            if isinstance(body.get("show_developer_tools"), bool):
                old_developer_tools = getattr(r._balancer, "show_developer_tools", False)
                r._balancer.show_developer_tools = body["show_developer_tools"]
                if old_developer_tools != body["show_developer_tools"]:
                    changed_flags.append(
                        "show_developer_tools: "
                        f"{old_developer_tools} → {body['show_developer_tools']}"
                    )
            if "graph_recognition_dev_model" in body:
                old_graph_choice = getattr(r._balancer, "graph_recognition_dev_model", "settings")
                r._balancer.graph_recognition_dev_model = body["graph_recognition_dev_model"]
                if old_graph_choice != body["graph_recognition_dev_model"]:
                    changed_flags.append(
                        f"graph_recognition_dev_model: {old_graph_choice} → {body['graph_recognition_dev_model']}")

            # Обработка copilot_modes (если переданы)
            cp = body.get("copilot_modes")
            if isinstance(cp, dict):
                old_cp = dict(r.copilot_modes)
                r.set_copilot_modes(cp)
                new_cp = r.copilot_modes
                if old_cp != new_cp:
                    changed_flags.append(
                        f"copilot_modes: {list(new_cp.keys()) or 'выключен'}")

            # Обработка copilot_auto_bridge (если передан)
            if isinstance(body.get("copilot_auto_bridge"), bool):
                old_ab = r.copilot_auto_bridge
                cd = body.get("copilot_auto_bridge_cooldown")
                cd = cd if isinstance(cd, int) else None
                r.set_copilot_auto_bridge(body["copilot_auto_bridge"], cooldown=cd)
                if old_ab != body["copilot_auto_bridge"]:
                    changed_flags.append(
                        f"copilot_auto_bridge: {old_ab} → {body['copilot_auto_bridge']}")

            # Обработка mode_models (если переданы)
            mm = body.get("mode_models")
            new_mm = r.mode_models
            if mm is not None:
                if not isinstance(mm, dict):
                    self._json({"error": "invalid 'mode_models' dict"}, 400)
                    return
                old_mm = r.mode_models
                r.set_mode_models(mm, force=True)
                new_mm = r.mode_models

                # Toast-всплывашка вместо карточки в фиде
                changes = []
                for mode in sorted(set(list(old_mm.keys()) + list(new_mm.keys()))):
                    old_v = old_mm.get(mode, "default")
                    new_v = new_mm.get(mode, "default")
                    if old_v != new_v:
                        changes.append(f"{mode}: {old_v} → {new_v}")
                if changes:
                    notify_user(
                        "success",
                        "🔀 Карта моделей обновлена",
                        "\n".join(changes),
                    )
            elif changed_flags:
                # Сохраним флаги даже без изменения mode_models
                r._balancer.save()

            self._json({
                "ok": True,
                "mode_models": new_mm,
                "copilot_modes": r.copilot_modes,
                "mode_models_locked": r._balancer.mode_models_locked,
                "auto_rebalance": r._balancer.auto_rebalance,
                "show_resource_learn_activity": getattr(r._balancer, "show_resource_learn_activity", True),
                "show_developer_tools": getattr(r._balancer, "show_developer_tools", False),
                "graph_recognition_dev_model": getattr(
                    r._balancer, "graph_recognition_dev_model", "settings"),
                "default_model": r._default_ollama_model or self.mind.model,
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ─── Пулы моделей (round-robin) ───

    def _h_model_pools_get(self):
        """GET /api/model_pools — текущие пулы моделей."""
        try:
            r = self.mind.tools.reflections
            pools = r.model_pools
            profiles = self.mind.config.get("model_profiles", {})

            # Добавляем human-readable инфо
            detailed = {}
            for name, pool in pools.items():
                models_info = []
                for pkey in pool.get("models", []):
                    p = profiles.get(pkey, {})
                    models_info.append({
                        "profile": pkey,
                        "model": p.get("model", pkey),
                        "provider": p.get("provider", "unknown"),
                    })
                detailed[name] = {
                    "models": pool.get("models", []),
                    "models_info": models_info,
                    "index": pool.get("index", 0),
                    "size": len(pool.get("models", [])),
                    "timeout": pool.get("timeout", 45),
                    "model_timeouts": pool.get("model_timeouts", {}),
                }

            # Какие modes привязаны к пулам
            mode_pool_map = {}
            for mode, val in r.mode_models.items():
                if isinstance(val, str) and val.startswith("pool:"):
                    mode_pool_map[mode] = val[5:]

            self._json({
                "pools": detailed,
                "mode_pool_assignments": mode_pool_map,
                "available_profiles": list(profiles.keys()),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_model_pools_set(self):
        """POST /api/model_pools — создать/обновить/удалить пулы.

        JSON: { "pools": {"fast_cloud": {"models": ["model_a", "model_b"]}} }
        Пустой models = удаление пула.
        Дополнительно: "assign": {"task": "fast_cloud"} — привязать mode к пулу.
        """
        try:
            body = self._body()
            r = self.mind.tools.reflections

            # Обработка пулов
            pools_data = body.get("pools")
            if pools_data is not None:
                if not isinstance(pools_data, dict):
                    self._json({"error": "'pools' must be a dict"}, 400)
                    return
                old_pools = r.model_pools
                r.set_model_pools(pools_data)
                new_pools = r.model_pools

                # Toast-всплывашка вместо карточки в фиде
                added = set(new_pools) - set(old_pools)
                removed = set(old_pools) - set(new_pools)
                changes = []
                if added:
                    changes.append(f"Добавлены: {', '.join(added)}")
                if removed:
                    changes.append(f"Удалены: {', '.join(removed)}")
                for name in sorted(set(old_pools) & set(new_pools)):
                    old_m = old_pools[name].get("models", [])
                    new_m = new_pools[name].get("models", [])
                    if old_m != new_m:
                        changes.append(
                            f"{name}: {len(old_m)} → {len(new_m)} моделей")
                if changes:
                    notify_user(
                        "success",
                        "🔄 Пулы моделей обновлены",
                        "\n".join(changes),
                    )

            # Обработка assign: привязка mode → pool
            assign = body.get("assign")
            if isinstance(assign, dict):
                mm = dict(r.mode_models)
                for mode, pool_name in assign.items():
                    if pool_name:
                        mm[mode] = f"pool:{pool_name}"
                    else:
                        # Пустое значение = снять pool-привязку
                        mm.pop(mode, None)
                r.set_mode_models(mm, force=True)

            self._json({
                "ok": True,
                "pools": r.model_pools,
                "mode_models": r.mode_models,
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_model_pools_validate(self):
        """POST /api/model_pools/validate — проверить доступность моделей."""
        try:
            r = self.mind.tools.reflections
            if not r:
                self._json({"error": "reflections not available"}, 503)
                return
            # Сброс rate-limit для ручного вызова
            r._last_pool_validate = 0
            result = r.validate_pool_models()
            self._json(result)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_ollama_models(self):
        """GET /api/ollama/models — список моделей из локального Ollama."""
        try:
            import requests as req
            host = self.mind.config.get("host", "localhost")
            port = self.mind.config.get("port", 11434)
            url = f"http://{host}:{port}/api/tags"
            r = req.get(url, timeout=5)
            if r.status_code == 200:
                data = r.json()
                models = []
                for m in data.get("models", []):
                    name = m.get("name", "")
                    if name:
                        models.append({
                            "name": name,
                            "size": m.get("size", 0),
                            "modified_at": m.get("modified_at", ""),
                            "family": m.get("details", {}).get("family", ""),
                            "parameter_size": m.get("details", {}).get("parameter_size", ""),
                        })
                self._json({"models": models, "host": f"{host}:{port}"})
            else:
                self._json({"models": [], "error": f"HTTP {r.status_code}"})
        except Exception as e:
            self._json({"models": [], "error": str(e)})

    def _h_profile_delete(self):
        """POST /api/settings/profile/delete — удалить профиль модели."""
        try:
            body = self._body()
            profile_key = (body.get("profile") or body.get("name") or "").strip()
            if not profile_key:
                return self._json({"error": "profile key required"}, 400)
            profiles = self.mind.config.get("model_profiles", {})
            if profile_key not in profiles:
                return self._json({"error": f"Профиль '{profile_key}' не найден"}, 404)
            # Нельзя удалить активный профиль
            if profile_key == self.mind.config.get("active_profile"):
                return self._json({"error": "Нельзя удалить активный профиль"}, 400)
            del profiles[profile_key]
            self.mind._save_config()
            # Очищаем кэш провайдеров рефлексий
            r = self.mind.tools.reflections
            r._provider_cache.pop(profile_key, None)
            self._json({"ok": True, "deleted": profile_key})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _h_model_profiles(self):
        self._json(self.mind.get_model_profiles())

    def _h_model_switch(self):
        body = self._body()
        target = (body.get("target") or body.get("model") or body.get("profile") or "").strip()
        if not target:
            return self._json({"success": False, "error": "empty target"}, 400)
        force = bool(body.get("force", False))
        result = self.mind.switch_model(target, force=force)
        status = 200 if result.get("success") or result.get("requires_confirmation") else 400
        self._json(result, status)

    def _h_cloud_check(self):
        """POST /api/cloud/check — check cloud provider accessibility."""
        body = self._body()
        cloud_name = (body.get("provider") or body.get("cloud_name") or "").strip()
        api_key = (body.get("api_key") or "").strip()
        if not cloud_name:
            return self._json({"success": False, "error": "cloud_name required"}, 400)
        result = self.mind.check_cloud(cloud_name, api_key)
        self._json(result)

    def _h_cloud_add_profile(self):
        """POST /api/cloud/add_profile — add cloud model profile."""
        body = self._body()
        name = (body.get("name") or body.get("profile_name") or "").strip()
        model = (body.get("model") or "").strip()
        cloud_name = (body.get("cloud_name") or body.get("provider") or "").strip()
        api_key = (body.get("api_key") or "").strip()
        cloud_base_url = (body.get("base_url") or body.get("cloud_base_url") or "").strip()
        folder_id = (body.get("folder_id") or "").strip()
        options = body.get("options", {})
        if not model or not cloud_name:
            return self._json({"success": False, "error": "model and cloud_name required"}, 400)
        result = self.mind.add_cloud_profile(
            name=name, model=model, cloud_name=cloud_name,
            api_key=api_key, cloud_base_url=cloud_base_url,
            folder_id=folder_id, options=options)
        self._json(result)

    # ── API: Vector Store Config (Embedding) ──

    def _h_vector_config_get(self):
        """GET /api/vector_config — текущая конфигурация embedding.

        Embedding работает НЕЗАВИСИМО от основного LLM-провайдера.
        По умолчанию — Ollama (nomic-embed-text).
        """
        config = self.mind.config
        vs = getattr(self.mind.tools, 'vector_store', None)
        vs_stats = vs.get_stats() if vs and vs.ready else {}
        self._json({
            **_vector_config_view(config),
            "status": vs_stats.get("provider_type", "unknown") if vs_stats else "not ready",
            "indexed_docs": vs_stats.get("total_docs", 0) if vs_stats else 0,
            "ready": bool(vs and vs.ready),
        })

    def _h_vector_config_set(self):
        """POST /api/vector_config — изменить конфигурацию embedding.

        JSON: {
          embed_provider: "ollama" | "openai_compat" | "disabled",
          embed_model: "nomic-embed-text",
          embed_base_url: "https://api.openai.com",  // для openai_compat
          embed_api_key: "sk-...",                    // для openai_compat
        }

        Сохраняет в конфиг и переконфигурирует VectorStore на лету. Ключ идёт
        в хранилище; пустое поле значит «не менялся»: браузер значения не видит.
        """
        try:
            body = self._body()
            config = self.mind.config

            new_key = (body.get("embed_api_key") or "").strip()
            if new_key:
                saved = self.mind.credential_store.put_system_secret(
                    cloud_key_service(EMBED_KEY_CLOUD), new_key,
                    notes="API key for the embedding provider",
                    require_encryption=True)
                if not saved.get("success"):
                    return self._json({"error": f"Ключ не сохранён: {saved.get('error')}"}, 500)
                config["embed_api_key"] = ""

            # Обновляем конфиг
            for key in ("embed_provider", "embed_model", "embed_base_url"):
                if key in body:
                    config[key] = body[key]

            # Сохраняем конфиг на диск
            self.mind._save_config()

            # Переконфигурируем VectorStore на лету
            vs = getattr(self.mind.tools, 'vector_store', None)
            if vs:
                ollama_url = f"http://{config.get('host', 'localhost')}:{config.get('port', 11434)}"
                vs._embedder.configure(
                    ollama_url=ollama_url,
                    model=config.get("embed_model", "nomic-embed-text"),
                    embed_provider=config.get("embed_provider", "ollama"),
                    embed_base_url=config.get("embed_base_url", ""),
                    embed_api_key=_embed_api_key(config),
                )

            self._json({"ok": True, "config": _vector_config_view(config)})
        except Exception as e:
            self._json({"error": str(e)}, 500)

    # ── API: Speech-to-Text Config (Whisper) ──

    _STT_MODEL_CHOICES = ("tiny", "base", "small", "medium", "large-v3")
    _STT_LANGUAGE_CHOICES = ("auto", "ru", "en", "uk", "be", "kk")

    def _h_stt_config_get(self):
        """GET /api/stt_config — текущие настройки распознавания речи.

        STT — это НЕ LLM. Используется faster-whisper в venv-сайдкаре.
        Настраиваются модель (размер) и язык-подсказка.
        """
        config = self.mind.config
        self._json({
            "stt_model": config.get("stt_model", "small"),
            "stt_language": config.get("stt_language", "ru"),
            "model_choices": list(self._STT_MODEL_CHOICES),
            "language_choices": list(self._STT_LANGUAGE_CHOICES),
            "backend": "faster-whisper",
            "note": "Распознаёт речь локально через faster-whisper. Это не LLM — выбирается размер модели Whisper.",
        })

    def _h_stt_config_set(self):
        """POST /api/stt_config — JSON: {stt_model, stt_language}."""
        try:
            import os as _os
            from audio.meeting_transcriber import (  # type: ignore
                STT_LANGUAGE_ENV_KEY,
                STT_MODEL_ENV_KEY,
                _load_whisper_model,
            )

            body = self._body()
            config = self.mind.config

            if "stt_model" in body:
                model = str(body["stt_model"] or "").strip()
                if not model:
                    self._json({"error": "stt_model must be non-empty"}, 400)
                    return
                config["stt_model"] = model
            if "stt_language" in body:
                lang = str(body["stt_language"] or "").strip().lower() or "auto"
                config["stt_language"] = lang

            self.mind._save_config()

            # Применить на лету: env для будущих сайдкаров + сброс кэша модели
            _os.environ[STT_MODEL_ENV_KEY] = config.get("stt_model", "small")
            _os.environ[STT_LANGUAGE_ENV_KEY] = config.get("stt_language", "ru")
            try:
                _load_whisper_model.cache_clear()
            except Exception:
                pass

            self._json({
                "ok": True,
                "stt_model": config.get("stt_model", "small"),
                "stt_language": config.get("stt_language", "ru"),
            })
        except Exception as e:
            self._json({"error": str(e)}, 500)
