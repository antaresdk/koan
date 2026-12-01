"""Карточка инструмента в окне Koan и кнопка «Сделать базовым» (ARCH-3437 С10).

GET  /api/tools/card?name=<инструмент>  — описание, аргументы, слой, вызовы; у созданного
                                          Koan плагина — его файлы и отпечаток
POST /api/tools/promote                 — {"name": "plugin:<имя>", "digest"}: сделать базовым

Сделать базовым можно только здесь, кнопкой человека: инструмента для этого у Koan нет.
"""
from pathlib import Path
from urllib.parse import parse_qs, urlparse

#: Причина отказа -> HTTP-статус ответа окну.
_STATUS = dict(bad_kind=400, bad_name=400, not_created=409, created_changed=409,
               exists_in_project=409, project_unknown=409)


class ToolCardHandlersMixin:
    """Окно Koan: карточка инструмента и перевод созданного плагина в базовые."""

    def _tool_card_tools(self):
        return getattr(self.mind, 'tools', None)

    def _created_plugin(self, tools, plugin):
        """Имя файла плагина, если его создал Koan (он лежит в папке созданного); иначе None."""
        from instruments_path import created_instruments_dir
        info = tools.plugin_loader.get_plugin_info(plugin) if tools else None
        if not info or not info.get('path'):
            return info, None
        path = Path(info['path']).resolve()
        created = created_instruments_dir(getattr(tools, 'workspace', None)).resolve()
        return info, (path.stem if path.parent == created else None)

    def _tool_calls(self, tools, plugin):
        """Сколько раз и когда последний раз вызывали плагин — из сущности `plugins`.

        Нет сущности — счёта нет (None), а не «ни разу»: вызовы считаются только в ней.
        """
        try:
            found = tools.entity_manager.list_entries('plugins', fields=['*'], filter_field='title',
                                                      filter_value=plugin, limit=1)
            items = found.get('items') or []
            if not items:
                return dict(call_count=None, last_called=None)
            data = items[0].get('data') or {}
            return dict(call_count=data.get('call_count', 0), last_called=data.get('last_called') or None)
        except Exception:
            return dict(call_count=None, last_called=None)

    def _tool_schema(self, tools, name):
        try:
            for schema in tools.get_ollama_tools():
                function = schema.get('function') or {}
                if function.get('name') == name:
                    return function
        except Exception:
            pass
        return {}

    def _h_tool_card(self):
        import project_promotion
        name = (parse_qs(urlparse(self.path).query).get('name') or [''])[0]
        tools = self._tool_card_tools()
        if not name or tools is None:
            self._json({'error': 'name'}, status=400)
            return
        try:
            function = self._tool_schema(tools, name)
            card = dict(name=name, description=function.get('description') or '',
                        args=(function.get('parameters') or {}).get('properties') or {},
                        layer='builtin', created=False, promotion=None, call_count=None, last_called=None)
            if name.startswith('plugin:'):
                plugin = name[len('plugin:'):]
                info, stem = self._created_plugin(tools, plugin)
                if info is None:
                    self._json({'error': 'unknown_tool'}, status=404)
                    return
                card.update(description=card['description'] or info.get('description') or '',
                            args=card['args'] or info.get('args') or {},
                            layer='created' if stem else info.get('layer') or 'base',
                            file=info.get('filename'), created=bool(stem), **self._tool_calls(tools, plugin))
                if stem:
                    card['promotion'] = project_promotion.state(
                        'plugin', stem, workspace=getattr(tools, 'workspace', None), preview=True)
            elif not function:
                self._json({'error': 'unknown_tool'}, status=404)
                return
            self._json(card)
        except project_promotion.PromotionRefused as refused:
            self._json({'error': refused.reason}, status=_STATUS.get(refused.reason, 400))
        except Exception as error:
            self._json({'error': type(error).__name__}, status=500)

    def _h_tool_promote(self):
        import project_promotion
        body = self._body()
        body = body if isinstance(body, dict) else {}
        name = str(body.get('name') or '')
        tools = self._tool_card_tools()
        try:
            stem = None
            if name.startswith('plugin:') and tools is not None:
                stem = self._created_plugin(tools, name[len('plugin:'):])[1]
            if not stem:
                raise project_promotion.PromotionRefused('not_created', name)
            answer = project_promotion.promote('plugin', stem, str(body.get('digest') or ''),
                                               workspace=getattr(tools, 'workspace', None))
        except project_promotion.PromotionRefused as refused:
            self._json({'error': refused.reason, 'detail': str(refused)},
                       status=_STATUS.get(refused.reason, 400))
            return
        except Exception as error:
            self._json({'error': type(error).__name__}, status=500)
            return
        try:
            from logger import log
            log.ok('projects', f"{name} сделан базовым по слову человека: {', '.join(answer['written'])}")
        except Exception:
            pass
        self._json(answer)
