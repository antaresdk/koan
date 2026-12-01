"""ModelsMixin — управление LLM-провайдерами и пулами для KoanReflections."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

from logger import log
from model_compat import infer_model_compat
from llm_provider import (
    create_provider, cloud_api_url, resolve_cloud_api_key, CLOUD_PROVIDERS,
)


@dataclass(frozen=True)
class GraphProfile:
    key: str
    kind: str
    model: str
    probe: str
    model_digest: str | None
    endpoint: str
    options: dict
    profile: dict


class ModelsMixin:
    """Методы управления per-mode моделями, пулами и провайдерами."""

    _PROVIDER_TIMEOUT_MISSING = object()

    def _get_or_create_provider(self, profile_key: str):
        """Получить (или создать) провайдер для профиля модели.

        Returns:
            (provider, model_name, compat_dict, options) или None при ошибке.
        """
        if profile_key in self._provider_cache:
            return self._provider_cache[profile_key]

        profiles = self._base_config.get("model_profiles", {})
        profile = profiles.get(profile_key)
        if not profile:
            log.warn("reflections",
                f"Профиль '{profile_key}' не найден в model_profiles — пропуск")
            return None

        try:
            pcfg = {
                "model":          profile.get("model", profile_key),
                "provider":       profile.get("provider", "ollama"),
                "cloud_name":     profile.get("cloud_name", ""),
                "cloud_base_url": profile.get("cloud_base_url", ""),
                "api_key":        profile.get("api_key", ""),
                "folder_id":      profile.get("folder_id", ""),
                "options":        deepcopy(profile.get("options", {})),
                "host":           self._base_config.get("host", "localhost"),
                "port":           self._base_config.get("port", 11434),
                "keepalive":      self._base_config.get("keepalive", "24h"),
            }
            prov = create_provider(pcfg)
            model_name = pcfg["model"]
            compat = infer_model_compat(model_name, profile.get("compat"))
            prof_options = deepcopy(profile.get("options", {}))
            entry = (prov, model_name, compat, prof_options)
            self._provider_cache[profile_key] = entry
            log.ok("reflections",
                f"Создан провайдер для профиля '{profile_key}': "
                f"{prov.provider_type} / {model_name}")
            return entry
        except Exception as e:
            log.warn("reflections",
                f"Не удалось создать провайдер для '{profile_key}': {e}")
            return None

    def graph_model(self, *, for_probe=False, allow_probe_load=False, describe_only=False,
                    allow_unloaded=False, allow_load=None, require_ollama=False):
        """The resource graph's model from its settings slot (РГ-04): ((provider, model, options), None)
        or (None, reason). Never another model in its place."""
        from graph_model import choose, _request_options
        from graph_model_policy import (GraphModelState, probe_identity, select,
                                        dev_model_profile,
                                        trusted_device_id, digest,
                                        ORIGINAL_CORPUS_MANIFEST_SHA256,
                                        installed_qwen, loaded_qwen, local_vision_api_identity)
        balancer = getattr(self, "_balancer", None)
        state = getattr(self, "_graph_model_state", None)
        if state is None:
            data_root = (getattr(self, "workspace", None) or
                         getattr(balancer, "_data_root", None))
            if not data_root:
                return None, "graph_state_unavailable"
            import instruments_path
            state = GraphModelState(Path(data_root) / "_graph_model_state.sqlite3",
                                    events_root=instruments_path.data_root())
        device_id = trusted_device_id()
        dev_model = (getattr(balancer, "graph_recognition_dev_model", "settings")
                     if getattr(balancer, "show_developer_tools", False) else "settings")
        selected, reason = select(self._base_config, self.mode_models, state, device_id,
                                  probe_bootstrap=for_probe and allow_probe_load,
                                  dev_model=dev_model, publish_availability=not describe_only,
                                  allow_unloaded=allow_unloaded or allow_load is not None,
                                  require_ollama=require_ollama or allow_load is not None)
        if selected is None:
            return None, reason
        profile_key, kind = selected
        profile = (self._base_config.get("model_profiles") or {}).get(profile_key) or {}
        dev_target = dev_model_profile(self._base_config, dev_model)
        if dev_target and dev_target[0] == profile_key:
            profile = dev_target[1]
        model = str(profile.get("model") or profile_key)
        host, port = self._base_config.get("host", "localhost"), self._base_config.get("port", 11434)
        actual_digest = installed_qwen(model, host, port) if kind == "local" else None
        if kind == "local_vision_api":
            actual_digest = local_vision_api_identity(profile)
        if kind in ("local", "local_vision_api") and not actual_digest:
            return None, "local_identity_unavailable"
        profile_identity = dict(profile, digest=actual_digest or profile.get("digest"))
        if not describe_only:
            import body_bridge
            body_bridge._graph_read()
        import graph_contracts
        limit = "num_predict" if kind == "local" else "max_tokens"
        effective_options = _request_options(profile.get("options"), limit, kind=kind)
        prompt_fingerprint = digest(dict(
            recognition=graph_contracts.ROLE_PROMPT,
            pair=graph_contracts.RICH_PAIR_PROMPT,
            recognition_version=graph_contracts.PROMPT_VERSION,
            pair_version=graph_contracts.PAIR_PROMPT_VERSION,
            pair_schema=graph_contracts.PAIR_SCHEMA))
        endpoint = (str(profile.get("cloud_base_url") or CLOUD_PROVIDERS.get(kind, ""))
                    if kind in ("deepseek", "local_vision_api") else
                    f"http://{self._base_config.get('host', 'localhost')}:{self._base_config.get('port', 11434)}")
        identity = probe_identity(
            device_id, profile_key, profile_identity,
            prompt_version=graph_contracts.PROMPT_VERSION,
            schema_version=graph_contracts.PAIR_SCHEMA,
            options=effective_options, endpoint=endpoint,
            prompt_digest=prompt_fingerprint,
            corpus_digest=ORIGINAL_CORPUS_MANIFEST_SHA256)
        if not identity:
            return None, "probe_corpus_unavailable"
        if describe_only:
            if (kind == "local" and not allow_unloaded
                    and not loaded_qwen(model, host, port, expected_digest=actual_digest)):
                return None, "local_not_loaded"
            return GraphProfile(profile_key, kind, model, identity, actual_digest, endpoint,
                                deepcopy(profile.get("options") or {}), deepcopy(profile)), None
        if not for_probe and state.probe_status(identity)["status"] != "passed":
            return None, "probe_required"
        if kind == "deepseek" and not state.cloud_allowed(device_id):
            return None, "cloud_consent_required"
        live_profile = getattr(self, "_graph_managed_profile", None)
        model_reason = None
        if live_profile is not None:
            def model_reason(*, require_loaded):
                latest, reason = live_profile(require_loaded=require_loaded)
                if latest is None:
                    return reason
                return None if latest.probe == identity else "graph_model_changed"

        if kind == "local" and allow_load is not None:
            from graph_model_policy import load_local_vision
            from mind.model_gate import ModelGate, derive_lock_key

            with ModelGate(lock_root=state.path.parent).try_guard(derive_lock_key(model)) as acquired:
                if not acquired:
                    return None, "koan_busy"
                def still_allowed():
                    return (allow_load() or (model_reason(require_loaded=False) if model_reason else None)
                            or allow_load())

                reason = load_local_vision(model, host, port, actual_digest, still_allowed)
                if reason is not None:
                    return None, reason

        # A graph identity must never reuse a cached provider after settings edits.
        provider_config = dict(profile=profile, host=host, port=port,
                               keepalive=self._base_config.get("keepalive", "24h"))
        profile_cache = self.__dict__.setdefault("_graph_profile_fingerprints", {})
        fingerprint = digest(provider_config)
        if profile_cache.get(profile_key) != fingerprint:
            self._provider_cache.pop(profile_key, None)
            profile_cache[profile_key] = fingerprint

        def profile_for_graph(key):
            if dev_target and dev_target[0] == key:
                pcfg = dict(profile, host=self._base_config.get("host", "localhost"),
                            port=self._base_config.get("port", 11434),
                            keepalive=self._base_config.get("keepalive", "24h"))
                if kind == "deepseek" and not pcfg.get("api_key"):
                    pcfg["api_key"] = getattr(self, "_graph_dev_api_key", "")
                try:
                    preset_provider = create_provider(pcfg)
                except Exception:
                    return None
                entry = (preset_provider, profile["model"], {"supports_vision": True},
                         deepcopy(profile.get("options") or {}))
            else:
                entry = self._get_or_create_provider(key)
            if entry is None:
                return None
            if kind in ("local", "local_vision_api") or (kind == "deepseek" and
                    (dev_model == "deepseek_1017" or
                     state.probe_status(identity)["status"] == "passed")):
                return (entry[0], entry[1], dict(entry[2] or {}, supports_vision=True), entry[3])
            return entry

        chosen = choose({"graph_model": profile_key}, profile_for_graph)
        if chosen[0] is None:
            return chosen
        provider, model, options = chosen[0]
        from graph_model import GuardedGraphProvider
        def current_identity():
            if model_reason is not None:
                return model_reason(require_loaded=True) is None
            live_balancer = getattr(self, "_balancer", None)
            live_dev_model = (getattr(live_balancer, "graph_recognition_dev_model", "settings")
                              if getattr(live_balancer, "show_developer_tools", False)
                              else "settings")
            if live_dev_model != dev_model:
                return False
            current, why = self.graph_model(for_probe=True,
                                           allow_probe_load=allow_probe_load)
            if why is not None or current is None:
                return False
            fresh = current[0]
            return (fresh.device_id == device_id and fresh.probe_identity == identity
                    and fresh.profile_key == profile_key and fresh.kind == kind)
        guarded = GuardedGraphProvider(provider, state, device_id=device_id,
                                      probe_identity=identity, consent_revision=state.status(device_id)["revision"]
                                      if kind == "deepseek" else None,
                                      profile_key=profile_key, model=model,
                                      config=self._base_config, kind=kind,
                                      for_probe=for_probe, current_identity=current_identity,
                                      model_digest=actual_digest,
                                      bootstrap_load=for_probe and allow_probe_load,
                                      allow_load=allow_load, model_reason=model_reason)
        return (guarded, model, options), None

    def _activate_mode_provider(self, mode: str) -> bool:
        """Переключить LLM-провайдер на модель, назначенную для данного mode.

        Поддерживает pool: префикс — round-robin по пулу моделей.

        Resolution order (Φ6):
            mode_models[mode] → group_models[group(mode)] → default model.

        Returns:
            True если провайдер был переключён, False если используется дефолтный.
        """
        default = self._default_ollama_model or ""
        profile_key = self._balancer.resolve_model(mode, global_default="")
        if not profile_key:
            # Нет per-mode/group override — проверяем, не пул ли в дефолте
            if not default.startswith("pool:"):
                return False
            profile_key = default

        _pool_timeout = 0
        if profile_key.startswith("pool:"):
            pool_name = profile_key[5:]
            resolved = self._balancer.resolve_pool_model(
                pool_name, skip_rate_limited=True)
            if not resolved:
                log.warn("reflections",
                    f"Пул '{pool_name}' для {mode} не найден/пуст/все rate-limited — дефолтный")
                return False
            profile_key, _pool_timeout = resolved
            log.data("reflections", "pool_rotation",
                f"{mode} → pool:{pool_name} → {profile_key} (timeout={_pool_timeout}s)")
            self._balancer.save()

        if profile_key == self._default_ollama_model:
            return False

        entry = self._get_or_create_provider(profile_key)
        if not entry:
            return False

        prov, model_name, compat, prof_options = entry
        self._llm_provider = prov
        self._ollama_model = model_name
        self._ollama_options = prof_options
        self._ollama_compat = compat
        self._active_mode_model = model_name
        self._active_pool_profile = profile_key

        prov.pool_mode = True

        if _pool_timeout > 0:
            self._saved_stream_timeout = self.STREAM_TIMEOUT  # type: ignore[has-type]
            self._saved_wall_timeout = self.MAX_LLM_WALL_TIMEOUT  # type: ignore[has-type]
            self.STREAM_TIMEOUT = _pool_timeout
            self.MAX_LLM_WALL_TIMEOUT = _pool_timeout * 2
            if hasattr(prov, 'timeout'):
                self._saved_provider_timeout = prov.timeout
                prov.timeout = _pool_timeout
            log.data("reflections", "pool_timeout",
                f"Таймауты снижены: stream={_pool_timeout}s, "
                f"wall={_pool_timeout * 2}s")

        log.data("reflections", "mode_model",
            f"{mode} → {model_name} ({prov.provider_type})")
        return True

    def _restore_default_provider(self):
        """Вернуть дефолтный LLM-провайдер после выполнения mode."""
        _st = getattr(self, '_saved_stream_timeout', None)
        if _st is not None:
            self.STREAM_TIMEOUT = _st
            self.MAX_LLM_WALL_TIMEOUT = self._saved_wall_timeout
            self._saved_stream_timeout = None
            self._saved_wall_timeout = None
        _pt = getattr(self, '_saved_provider_timeout', None)
        if _pt is not None and hasattr(self._llm_provider, 'timeout'):
            self._llm_provider.timeout = _pt
            self._saved_provider_timeout = None
        self._llm_provider = self._default_llm_provider
        self._ollama_model = self._default_ollama_model
        self._ollama_options = self._default_ollama_options
        self._ollama_compat = self._default_ollama_compat
        self._active_mode_model = None

    def resolve_action_model(self, mode: str, *, explicit_model: str = "") -> str:
        """Единый резолвер: какая модель назначена действию/режиму."""
        explicit = str(explicit_model or "").strip()
        if explicit:
            return explicit

        current_mode = str(getattr(self, "_current_mode", "") or "")
        current_model = str(getattr(self, "_ollama_model", "") or "")
        active_mode_model = str(getattr(self, "_active_mode_model", "") or "")
        if current_mode == mode:
            return current_model or active_mode_model or str(
                getattr(self, "_default_ollama_model", "") or ""
            )

        default_model = str(getattr(self, "_default_ollama_model", "") or "")
        balancer = getattr(self, "_balancer", None)
        if balancer is None:
            return current_model or active_mode_model or default_model

        profile_key = balancer.resolve_model(mode, global_default=default_model)
        if not profile_key:
            return current_model or active_mode_model or default_model
        if str(profile_key).startswith("pool:"):
            return str(profile_key)

        entry = self._get_or_create_provider(str(profile_key))
        if entry:
            _, model_name, _, _ = entry
            return str(model_name or default_model or profile_key)
        return str(profile_key or default_model)

    def _capture_provider_state(self) -> Dict[str, Any]:
        """Снимок provider/model runtime для временного mode-override."""
        provider = getattr(self, "_llm_provider", None)
        provider_timeout = self._PROVIDER_TIMEOUT_MISSING
        if provider is not None and hasattr(provider, "timeout"):
            provider_timeout = getattr(provider, "timeout")
        return {
            "llm_provider": provider,
            "ollama_model": getattr(self, "_ollama_model", None),
            "ollama_options": deepcopy(getattr(self, "_ollama_options", {}) or {}),
            "ollama_compat": deepcopy(getattr(self, "_ollama_compat", {}) or {}),
            "active_mode_model": getattr(self, "_active_mode_model", None),
            "active_pool_profile": getattr(self, "_active_pool_profile", None),
            "current_mode": getattr(self, "_current_mode", None),
            "stream_timeout": getattr(self, "STREAM_TIMEOUT", None),
            "wall_timeout": getattr(self, "MAX_LLM_WALL_TIMEOUT", None),
            "provider_timeout": provider_timeout,
        }

    def _restore_provider_state(self, state: Dict[str, Any]) -> None:
        """Восстановить provider/model runtime после временного override."""
        self._llm_provider = state.get("llm_provider")
        self._ollama_model = state.get("ollama_model")
        self._ollama_options = state.get("ollama_options") or {}
        self._ollama_compat = state.get("ollama_compat") or {}
        self._active_mode_model = state.get("active_mode_model")
        self._active_pool_profile = state.get("active_pool_profile")
        self._current_mode = state.get("current_mode")

        if state.get("stream_timeout") is not None:
            self.STREAM_TIMEOUT = state["stream_timeout"]
        if state.get("wall_timeout") is not None:
            self.MAX_LLM_WALL_TIMEOUT = state["wall_timeout"]

        provider_timeout = state.get("provider_timeout", self._PROVIDER_TIMEOUT_MISSING)
        if (
            provider_timeout is not self._PROVIDER_TIMEOUT_MISSING
            and self._llm_provider is not None
            and hasattr(self._llm_provider, "timeout")
        ):
            self._llm_provider.timeout = provider_timeout

    def call_mode_llm(self, mode: str, prompt: str, *, system: str = None):
        """Вызвать LLM для конкретного режима через mode_models/group_models."""
        current_mode = str(getattr(self, "_current_mode", "") or "")
        current_model = str(getattr(self, "_ollama_model", "") or "")
        if current_mode == mode and current_model:
            return self._call_ollama_interruptible(prompt, system=system)

        saved = self._capture_provider_state()
        try:
            self._current_mode = mode
            switched = self._activate_mode_provider(mode)
            if not switched:
                if saved.get("ollama_model") != getattr(self, "_default_ollama_model", None):
                    self._llm_provider = self._default_llm_provider
                    self._ollama_model = self._default_ollama_model
                    self._ollama_options = self._default_ollama_options
                    self._ollama_compat = self._default_ollama_compat
                self._active_mode_model = self.resolve_action_model(mode)
            return self._call_ollama_interruptible(prompt, system=system)
        finally:
            self._restore_provider_state(saved)

    @property
    def mode_models(self) -> Dict[str, str]:
        """Текущая карта mode → profile_key."""
        return dict(self._balancer.mode_models)

    def set_mode_models(self, mapping: Dict[str, str], *, force: bool = False):
        """Установить карту mode → profile_key."""
        if self._balancer.mode_models_locked and not force:
            log.warn("reflections",
                     "mode_models заблокированы (mode_models_locked=true), "
                     "авто-изменение отклонено")
            return
        # Единый источник правды — ASSIGNABLE_MODES в mode_registry.
        from .mode_registry import valid_mode_ids
        valid_modes = valid_mode_ids()
        clean = {}
        for mode, profile in mapping.items():
            if mode in valid_modes and profile:
                clean[mode] = str(profile).strip()
        self._balancer.mode_models = clean
        self._balancer.save()
        self._provider_cache.clear()
        log.ok("reflections", f"Карта mode_models обновлена: {clean}")

    # ─── Group-level model defaults (Φ6) ───

    @property
    def group_models(self) -> Dict[str, str]:
        """Текущая карта group → profile_key (consciousness/subconscious/special)."""
        return dict(self._balancer.group_models)

    def set_group_models(self, mapping: Dict[str, str]):
        """Установить group-level дефолтные модели.

        Перетирает только переданные группы. Пустое значение удаляет запись
        для группы (возврат к глобальному дефолту).

        Args:
            mapping: {"consciousness": "profile_or_pool", "subconscious": "..."}
        """
        from .mode_registry import VALID_GROUPS
        current = dict(self._balancer.group_models)
        for group, value in mapping.items():
            if group not in VALID_GROUPS:
                log.warn("reflections",
                         f"set_group_models: неизвестная группа '{group}' — пропуск")
                continue
            value = str(value or "").strip()
            if value:
                current[group] = value
            else:
                current.pop(group, None)
        self._balancer.group_models = current
        self._balancer.save()
        self._provider_cache.clear()
        log.ok("reflections", f"Карта group_models обновлена: {current}")

    # ─── Пулы моделей (round-robin) ───

    @property
    def model_pools(self) -> Dict[str, dict]:
        """Текущие пулы моделей: {pool_name: {models: [...], index: N}}."""
        return {k: dict(v) for k, v in self._balancer.model_pools.items()}

    def set_model_pools(self, pools: Dict[str, dict]):
        """Установить/обновить пулы моделей."""
        profiles = self._base_config.get("model_profiles", {})
        clean: Dict[str, dict] = {}
        warnings: list[str] = []

        for name, pool_cfg in pools.items():
            name = str(name).strip()
            if not name:
                continue
            if isinstance(pool_cfg, list):
                pool_cfg = {"models": pool_cfg}
            if not isinstance(pool_cfg, dict):
                continue
            models = pool_cfg.get("models", [])
            if not isinstance(models, list) or not models:
                continue

            valid_models = []
            for m in models:
                m = str(m).strip()
                if m in profiles:
                    valid_models.append(m)
                else:
                    warnings.append(
                        f"Модель '{m}' не найдена в profiles — пропущена")

            if valid_models:
                old_pool = self._balancer.model_pools.get(name, {})
                old_index = old_pool.get("index", 0) if old_pool else 0
                timeout_val = int(pool_cfg.get("timeout", old_pool.get("timeout", 45)))
                timeout_val = max(10, min(300, timeout_val))
                p = {
                    "models": valid_models,
                    "index": old_index % len(valid_models),
                    "timeout": timeout_val,
                }
                mt_raw = pool_cfg.get("model_timeouts", {})
                if isinstance(mt_raw, dict) and mt_raw:
                    mt = {}
                    for m, t in mt_raw.items():
                        if m in valid_models:
                            mt[m] = max(10, min(300, int(t)))
                    if mt:
                        p["model_timeouts"] = mt
                clean[name] = p

        self._balancer.model_pools = clean
        self._balancer.save()
        self._provider_cache.clear()
        if warnings:
            log.warn("reflections", f"Pool warnings: {'; '.join(warnings)}")
        log.ok("reflections", f"Пулы моделей обновлены: {list(clean.keys())}")

    # ─── Валидация пулов (авто-замена удалённых моделей) ───

    _POOL_VALIDATE_INTERVAL = 6 * 3600  # Раз в 6 часов

    def validate_pool_models(self) -> dict:
        """Проверить доступность моделей в пулах через API провайдера.

        Если модель удалена — заменить на другую доступную free-модель.
        Returns: {"checked": int, "replaced": {"old": "new"}, "errors": [...]}
        """
        import time as _time
        pools = self._balancer.model_pools
        if not pools:
            return {"checked": 0, "replaced": {}, "errors": []}

        last = getattr(self, '_last_pool_validate', 0)
        if _time.monotonic() - last < self._POOL_VALIDATE_INTERVAL:
            return {"checked": 0, "replaced": {}, "errors": ["skipped: too recent"]}
        self._last_pool_validate = _time.monotonic()

        profiles = self._base_config.get("model_profiles", {})
        result = {"checked": 0, "replaced": {}, "errors": []}
        updated = False

        provider_models = {}
        for pool in pools.values():
            for pkey in pool.get("models", []):
                prof = profiles.get(pkey, {})
                if prof.get("provider") != "openai_compat":
                    continue
                cloud = prof.get("cloud_name", "")
                base_url = (prof.get("cloud_base_url")
                            or CLOUD_PROVIDERS.get(cloud, "")).rstrip("/")
                api_key = resolve_cloud_api_key(cloud, prof.get("api_key", ""))
                if base_url and base_url not in provider_models:
                    try:
                        fetched = self._fetch_available_models(
                            base_url, api_key, cloud)
                        provider_models[base_url] = fetched
                    except Exception as e:
                        result["errors"].append(f"{cloud}: {e}")

        for pool_name, pool in list(pools.items()):
            models = pool.get("models", [])
            new_models = []
            for pkey in models:
                result["checked"] += 1  # type: ignore[operator]
                prof = profiles.get(pkey, {})
                if prof.get("provider") != "openai_compat":
                    new_models.append(pkey)
                    continue
                cloud = prof.get("cloud_name", "")
                base_url = (prof.get("cloud_base_url")
                            or CLOUD_PROVIDERS.get(cloud, "")).rstrip("/")
                available = provider_models.get(base_url)
                if available is None:
                    new_models.append(pkey)
                    continue
                model_id = prof.get("model", pkey)
                if model_id in available:
                    new_models.append(pkey)
                else:
                    replacement = self._find_replacement_model(
                        model_id, available, profiles, cloud, base_url)
                    if replacement:
                        new_models.append(replacement)
                        result["replaced"][pkey] = replacement  # type: ignore[index]
                        log.warn("reflections",
                            f"Pool '{pool_name}': модель '{pkey}' удалена "
                            f"→ замена на '{replacement}'")
                    else:
                        result["errors"].append(
                            f"Pool '{pool_name}': '{pkey}' удалена, замена не найдена")
                        log.warn("reflections",
                            f"Pool '{pool_name}': '{pkey}' удалена, нет замены")

            if new_models != models:
                pool["models"] = new_models
                pool["index"] = pool.get("index", 0) % max(len(new_models), 1)
                mt = pool.get("model_timeouts", {})
                if mt:
                    pool["model_timeouts"] = {
                        k: v for k, v in mt.items() if k in new_models}
                updated = True

        if updated:
            self._balancer.save()
            self._provider_cache.clear()
            if result["replaced"] and self._feed:
                changes = [f"{old} → {new}"
                           for old, new in result["replaced"].items()]
                self._push_feed(
                    "pool_models_updated",
                    "🔄 Пул: модели обновлены",
                    "\n".join(changes),
                    {"replaced": result["replaced"]},
                    source="reflection_engine")
            log.ok("reflections",
                f"Pool validation: checked={result['checked']}, "
                f"replaced={len(result['replaced'])}")  # type: ignore[arg-type]
        return result

    def _fetch_available_models(
            self, base_url: str, api_key: str, cloud: str
    ) -> set:
        """Получить множество доступных model id с API провайдера."""
        import requests as req
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        url = cloud_api_url(cloud, base_url, "models")
        r = req.get(url, headers=headers, timeout=15)
        r.raise_for_status()
        data = r.json()
        return {m["id"] for m in data.get("data", []) if m.get("id")}

    def _find_replacement_model(
            self, removed_id: str, available: set,
            profiles: dict, cloud: str, base_url: str
    ) -> str | None:
        """Найти замену удалённой модели."""
        is_free = removed_id.endswith(":free")

        for pkey, prof in profiles.items():
            if prof.get("cloud_name") != cloud:
                continue
            mid = prof.get("model", pkey)
            if mid in available:
                if is_free and not mid.endswith(":free"):
                    continue
                return pkey

        if is_free:
            for mid in sorted(available):
                if mid.endswith(":free") and mid not in {
                        p.get("model", k) for k, p in profiles.items()}:
                    new_key = mid
                    profiles[new_key] = {
                        "model": mid,
                        "provider": "openai_compat",
                        "cloud_name": cloud,
                        "cloud_base_url": base_url,
                        "api_key": "",  # ключ облака читается из хранилища
                        "options": {},
                    }
                    self._save_config()
                    log.ok("reflections",
                        f"Авто-создан профиль '{new_key}' для замены")
                    return new_key
        return None

    def _save_config(self):
        """Сохранить текущий конфиг (model_profiles и т.д.)."""
        try:
            import json
            cfg_path = Path(self.workspace) / "_config" / "ollama_config.json"
            if cfg_path.exists():
                with open(cfg_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                data["model_profiles"] = self._base_config.get("model_profiles", {})
                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            log.warn("reflections", f"Ошибка сохранения конфига: {e}")

    def _check_model_integrity(self):
        """Проверить что основная модель не дрифтнула от pinned_model."""
        try:
            import json
            cfg_path = Path(self.workspace) / "_config" / "ollama_config.json"
            if not cfg_path.exists():
                return
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            pinned = data.get("pinned_model")
            current = data.get("model", "")
            if pinned and current != pinned:
                log.warn("reflections",
                    f"Model integrity: config drifted {current} → restoring {pinned}")
                data["model"] = pinned
                data["active_profile"] = pinned
                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                self._base_config["model"] = pinned
                self._base_config["active_profile"] = pinned
        except Exception as e:
            log.warn("reflections", f"Model integrity check error: {e}")
