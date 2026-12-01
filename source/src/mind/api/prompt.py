"""
PromptMixin — Системный промпт агентского режима.

Используется executor.py и llm_call_wrapper.py: на каждый ход ReAct-цикла
собирается актуальный системный промпт (RAG-driven через PromptBuilder)
и дампится в `_logs/last_prompt_gui.txt` для инспекции через
`/api/last-prompt`.
"""
from pathlib import Path

from prompts.base import PromptBuilder


class PromptMixin:
    """Миксин: формирование системного промпта для агентского режима Koan."""

    def _get_prompt_builder(self) -> PromptBuilder:
        """Получить PromptBuilder (lazy init если нет в consciousness)."""
        if hasattr(self, 'prompt_builder') and self.prompt_builder:  # type: ignore[has-type]
            return self.prompt_builder  # type: ignore[has-type]
        # Fallback: создать локально
        prompts_dir = Path(__file__).parent.parent / "prompts"
        user_dir = None
        if hasattr(self, 'tools') and hasattr(self.tools, 'data_root'):
            user_dir = Path(self.tools.data_root) / "_config" / "prompts"
        builder = PromptBuilder(prompts_dir, user_dir)
        if hasattr(self, 'instruction_index') and self.instruction_index:  # type: ignore[has-type]
            builder.wire_instruction_index(self.instruction_index)  # type: ignore[has-type]
        if hasattr(self, 'error_learner') and self.error_learner:  # type: ignore[has-type]
            builder.wire_error_learner(self.error_learner)  # type: ignore[has-type]
        self.prompt_builder = builder
        return builder

    def _get_agent_system_prompt(
        self,
        task_hint: str = "",
        allowed_tools: "set | None" = None,
        *, _continuation_client=None,
    ) -> str:
        """Системный промпт для агентского режима.

        Args:
            task_hint: текст запроса (для динамического выбора секций)
            allowed_tools: whitelist of tool names actually offered to the
                LLM in this turn. When provided, the TOOLS overview is
                filtered to mirror it (no ~60 entity types dumped for
                ``"open notepad"``). Plugin names use ``plugin:foo`` form.
        """
        builder = self._get_prompt_builder()

        tools_prompt = self.tools.get_tools_for_prompt(allowed_tools=allowed_tools,
            **({"_continuation_client": _continuation_client} if _continuation_client is not None else {}))
        context_block = self.context.get_context_for_prompt()

        # Переменные для подстановки в .md секциях
        kwargs = {
            "workspace": self.tools.workspace,
            "projects_dir": self.tools.projects_dir,
            "build_dir": self.tools.build_dir,
            "model": self.model,
            "base_url": self.base_url,
            "response_language": __import__("ui_language").prompt_name_for_code(
                __import__("ui_language").resolve_ui_language(self.config),
            ),
        }

        # Сборка промпта: RAG-driven если InstructionIndex подключён,
        # иначе fallback на keyword matching
        extra = ["rules_files", "format_plan", "rules_chat"]
        prompt = builder.build_dynamic(
            task_hint, mode="chat",
            extra_sections=extra,
            **kwargs,
        )

        # Пользовательский system_prompt.md
        data_root = Path(self.tools.data_root) if hasattr(self.tools, 'data_root') else None
        custom_prompt = builder.load_custom_prompt(data_root) if data_root else ""

        # Сборка итогового промпта
        parts = [prompt]
        if custom_prompt:
            parts.append(custom_prompt)
        parts.append(
            f"ENV: {self.model} @ {self.base_url}, dir: {self.tools.workspace}")
        if context_block:
            parts.append(context_block)
        parts.append(tools_prompt)

        return "\n\n".join(parts)

    def _dump_last_gui_prompt(self, messages: list, tools: list | None = None) -> None:
        """Записать последний полный prompt GUI-агента в `_logs/last_prompt_gui.txt`.

        Используется endpoint-ом `/api/last-prompt` для инспекции того, что
        реально видит LLM. Симметрично BG-дампу в reflections/agent.py.

        Вызывается из `llm_call_wrapper._call_once` перед `provider.chat(...)`.
        """
        try:
            import os
            import json as _json
            data_root = getattr(self.tools, "data_root", None)
            if not data_root:
                return
            logs_dir = os.path.join(data_root, "_logs")
            os.makedirs(logs_dir, exist_ok=True)
            parts = []
            for m in messages or []:
                role = m.get("role", "?")
                content = m.get("content", "")
                if isinstance(content, (list, dict)):
                    content = _json.dumps(content, ensure_ascii=False)
                parts.append(f"=== {role} ===\n{content}")
            dump = "\n\n".join(parts)
            if tools:
                dump += (
                    f"\n\n=== tools ({len(tools)}) ===\n"
                    + _json.dumps(tools, ensure_ascii=False, indent=2)
                )
            with open(os.path.join(logs_dir, "last_prompt_gui.txt"),
                      "w", encoding="utf-8") as f:
                f.write("# GUI agent prompt (chat messages + tools)\n")
                f.write(
                    f"# model={getattr(self, 'model', '?')}, "
                    f"messages={len(messages) if messages else 0}, "
                    f"tools={len(tools) if tools else 0}\n\n"
                )
                f.write(dump)
        except Exception:
            pass

