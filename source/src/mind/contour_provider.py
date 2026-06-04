"""contour_provider.py — внешний резолвер LLMProvider для контуров.

Этот модуль связывает абстракцию контура (`koan_contour.ContourConfig`,
которая знает только ИМЯ модели) и фабрику провайдеров
(`llm_provider.create_provider`, которая знает Ollama / OpenAI-compat /
Pool).

Контур НЕ должен знать какой провайдер используется. Решение принимает
этот модуль на основе:

  1. `task_model` (если задан в задаче — pin'ится навсегда),
  2. `policy[contour].model` (дефолт контура из contour_policy.json),
  3. `default_model` fallback.

Имя модели + общий `base_config` (host, api_key, cloud_name, …) →
`create_provider` сам выбирает класс провайдера.

Пример:

    base = {"provider": "ollama", "host": "127.0.0.1", "port": 11434}
    provider = get_provider_for_contour(
        "subconscious",
        base_config=base,
        data_root=Path("build/data"),
        default_model="gemma3:4b",
    )
    # → OllamaProvider с моделью из policy[subconscious].model
    # (или "gemma3:4b" если policy не указала)

    # Pin'ованная задача:
    provider = get_provider_for_contour(
        "conscious",
        base_config=base,
        task_model="gpt-4o",
    )
    # → провайдер с моделью "gpt-4o" (контур игнорируется в части модели)
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Union

from koan_contour import (
    CONTOUR_SUBCONSCIOUS,
    ContourConfig,
    load_contour_policy,
)
from llm_provider import LLMProvider, create_provider


def resolve_model_for_contour(
    contour: str,
    *,
    task_model: str = "",
    policy: Optional[Dict[str, ContourConfig]] = None,
    data_root: Union[str, Path, None] = None,
    default_model: str = "",
) -> str:
    """Чистая функция: решить какое имя модели использовать.

    Приоритет:
      1. `task_model` (pin задачи) — всегда выигрывает.
      2. `policy[contour].model` — дефолт контура.
      3. `default_model` — общий fallback.
      4. "" — пусть провайдер решает.

    Если `policy` не передана и `data_root` указан — загружается из
    contour_policy.json. Если ни того ни другого — используется
    in-memory дефолтная политика.
    """
    pinned = (task_model or "").strip()
    if pinned:
        return pinned

    if policy is None:
        if data_root is not None:
            policy = load_contour_policy(
                data_root, default_model=default_model,
            )
        else:
            policy = load_contour_policy(
                Path("."), default_model=default_model,
            )

    cfg = policy.get(contour) or policy.get(CONTOUR_SUBCONSCIOUS)
    if cfg is None:
        return default_model
    model = (cfg.model or "").strip()
    return model or default_model


def get_provider_for_contour(
    contour: str,
    *,
    base_config: Dict[str, Any],
    task_model: str = "",
    policy: Optional[Dict[str, ContourConfig]] = None,
    data_root: Union[str, Path, None] = None,
    default_model: str = "",
) -> LLMProvider:
    """Создать LLMProvider для контура.

    Контур задаёт ИМЯ модели; `base_config` — всё остальное (provider,
    host, api_key, cloud_name, options). Если `task_model` задан — он
    pin'ится и переопределяет имя модели контура.

    Args:
        contour:       "conscious" | "subconscious" | произвольное имя.
        base_config:   Общий конфиг провайдера (без model). Может
                       содержать `provider`, `host`, `port`, `api_key`,
                       `cloud_name`, `cloud_base_url`, `options`, …
        task_model:    Pin'ованная модель задачи (имеет высший приор-т).
        policy:        Уже загруженная политика (опционально, для тестов
                       и кэша).
        data_root:     Если `policy` не задана — откуда грузить.
        default_model: Fallback если ни task_model ни policy не дали имя.

    Returns:
        LLMProvider (Ollama / OpenAI-compat / Pool / …) — выбран
        `create_provider` снаружи.
    """
    model = resolve_model_for_contour(
        contour,
        task_model=task_model,
        policy=policy,
        data_root=data_root,
        default_model=default_model,
    )

    config: Dict[str, Any] = dict(base_config or {})
    if model:
        config["model"] = model

    return create_provider(config)
