"""Допуск инструмента к сущностям и ключам по типам (ARCH-3437 С12, T-3449).

У каждого инструмента — плагина и созданного менеджера сущностей — свой мост к Koan,
суженный по списку допуска. Плагин объявляет список сам::

    TOOL_ACCESS = {
        "read":        ["channel"],          # типы сущностей, которые читает
        "write":       ["openrouter_stats"], # типы, которые пишет (запись включает чтение)
        "credentials": ["openrouter"],       # сервисы хранилища ключей
    }

Что вне списка, мосту не видно: чтение и запись чужого типа получают отказ, список
типов показывает только свои, ключ чужого сервиса не выдаётся ни инструментом
`credential_*`, ни приватным путём `credential_resolve`.

Инструмент, созданный собранным Koan (слой `extension` — `build/instruments/created`,
`build/entities/created`), сверх того:

- ключей не получает вовсе, что бы ни объявил;
- личных типов людей (`PERSONAL_TYPES`) не видит, что бы ни объявил;
- звёздочку `*` в списке не получает — только имена типов;
- не зовёт `shell` и не трогает файлами каталог данных, папки ключей и личных данных;
- не регистрируется, если его код обходит мост (`created_code_violations`).

Плагин в одном процессе с Koan песочницей не изолирован: проверка кода поднимает
планку, но не равна отдельному процессу. Базовый инструмент — код, который человек
сделал базовым (С10), — держится своего объявления на мосту, а внутренности моста
ему открыты, как и раньше.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional

from credentials import is_system_secret, service_from_ref


# Личные данные людей: запись описывает человека — его профиль, идентификаторы, голос,
# слова, встречи или активность. Созданному Koan инструменту они не видны никогда.
PERSONAL_TYPES: FrozenSet[str] = frozenset({
    "person_profile", "person_policy", "person_identifier", "person_episode_link",
    "person_link", "identifier_sighting", "voiceprints",
    "user_profile", "external_profile",
    "user_message", "channel_message", "inter_agent_message", "graph_channel_thread",
    "meeting", "dialog_shadow", "participant_observation",
    "user_activity_log", "device_activity", "activity",
    "login_sequences", "relay_connection",
})

ENTITY_READ_TOOLS = frozenset({"entity_list", "entity_detail", "entity_search"})
ENTITY_WRITE_TOOLS = frozenset({"entity_add", "entity_update", "entity_remove"})
CREDENTIAL_TOOLS = frozenset({
    "credential_get", "credential_list", "credential_save", "credential_update",
})
FILE_TOOLS = frozenset({
    "read_file", "write_file", "list_dir", "tree", "find", "file_info", "grep", "count_lines",
})
# Созданному инструменту закрыто то, чем мост обходится целиком.
CREATED_DENIED_TOOLS = frozenset({"shell"})

# Имена папок, внутрь которых созданный инструмент файлами не ходит.
_PROTECTED_DIR_NAMES = frozenset({"_credentials", "_pii", "keystore"})

_SINGULAR_TO_PLURAL = {"task": "tasks", "memory": "memories",
                       "context": "contexts", "project": "projects"}

LAYER_CREATED = "extension"


def _names(value: Any) -> FrozenSet[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(str(v).strip() for v in value if isinstance(v, str) and v.strip())


def normalize_type(type_id: Any) -> str:
    t = str(type_id or "").strip()
    return _SINGULAR_TO_PLURAL.get(t, t)


@dataclass(frozen=True)
class ToolAccess:
    """Список допуска одного инструмента."""

    name: str
    read: FrozenSet[str] = frozenset()
    write: FrozenSet[str] = frozenset()
    credentials: FrozenSet[str] = frozenset()
    created: bool = False

    @classmethod
    def declare(cls, name: str, declaration: Any, *, created: bool = False) -> "ToolAccess":
        """Список из объявления `TOOL_ACCESS` с правилами созданного инструмента."""
        decl = declaration if isinstance(declaration, dict) else {}
        write = frozenset(normalize_type(t) for t in _names(decl.get("write")))
        read = frozenset(normalize_type(t) for t in _names(decl.get("read"))) | write
        creds = frozenset(s.lower() for s in _names(decl.get("credentials")))
        if created:
            read = frozenset(t for t in read if t != "*" and t not in PERSONAL_TYPES)
            write = frozenset(t for t in write if t != "*" and t not in PERSONAL_TYPES)
            creds = frozenset()
        return cls(name=name, read=read, write=write, credentials=creds, created=created)

    @classmethod
    def for_module(cls, name: str, module: Any, layer: str) -> "ToolAccess":
        return cls.declare(name, getattr(module, "TOOL_ACCESS", None),
                           created=(layer == LAYER_CREATED))

    def _allows(self, names: FrozenSet[str], type_id: str) -> bool:
        if self.created and type_id in PERSONAL_TYPES:
            return False
        return type_id in names or "*" in names

    def can_read(self, type_id: Any) -> bool:
        return self._allows(self.read, normalize_type(type_id))

    def can_write(self, type_id: Any) -> bool:
        return self._allows(self.write, normalize_type(type_id))

    def can_credential(self, ref_or_service: Any) -> bool:
        if self.created:
            return False
        service = service_from_ref(str(ref_or_service or ""))
        if not service or is_system_secret(service):
            return False
        return service in self.credentials or "*" in self.credentials

    def as_dict(self) -> Dict[str, Any]:
        return {"read": sorted(self.read), "write": sorted(self.write),
                "credentials": sorted(self.credentials), "created": self.created}


def _refusal(access: ToolAccess, what: str) -> Dict[str, Any]:
    return {
        "success": False,
        "error": f"Инструменту '{access.name}' нет допуска: {what}",
        "reason": "no_access",
        "access": access.as_dict(),
    }


def _resolve(path: Any, base: Optional[Path]) -> Optional[Path]:
    try:
        p = Path(str(path)).expanduser()
        if not p.is_absolute() and base is not None:
            p = base / p
        return Path(os.path.abspath(p))
    except Exception:
        return None


def _within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


class ScopedKoanBridge:
    """Мост одного инструмента: тот же Koan, но в пределах его списка допуска.

    Базовому инструменту отдаются и внутренности общего моста (`_tools_manager`,
    `_entity_manager`) — по ним ходят базовые плагины, сделанные человеком. Созданному
    они не отдаются: `_tools_manager` и `_entity_manager` у него `None`.
    """

    def __init__(self, shared: Any, access: ToolAccess):
        self.__shared = shared
        self.access = access
        if access.created:
            self._tools_manager = None
            self._entity_manager = None
        else:
            self._tools_manager = getattr(shared, "_tools_manager", None)
            self._entity_manager = getattr(shared, "_entity_manager", None)

    def __getattr__(self, name: str):
        # Прочие атрибуты общего моста (`ALLOWED_TOOLS`, `device_hmac_key`, …) видит только
        # базовый инструмент; созданному их нет.
        access = self.__dict__.get("access")
        if access is None or access.created or name.startswith("_ScopedKoanBridge"):
            raise AttributeError(name)
        return getattr(self.__dict__["_ScopedKoanBridge__shared"], name)

    # ── проверка ──

    def _protected_roots(self) -> List[Path]:
        roots: List[Path] = []
        tm = getattr(self.__shared, "_tools_manager", None)
        data_root = getattr(tm, "data_root", None)
        if data_root:
            roots.append(Path(os.path.abspath(str(data_root))))
        try:
            from credential_key import default_os_keystore_dir
            roots.append(Path(os.path.abspath(default_os_keystore_dir())))
        except Exception:
            pass
        return roots

    def _file_refusal(self, tool_name: str, kwargs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        tm = getattr(self.__shared, "_tools_manager", None)
        base = getattr(tm, "workspace", None)
        base = Path(str(base)) if base else None
        raw = [kwargs.get(k) for k in ("path", "root", "directory", "dir", "dest", "src")
               if kwargs.get(k)]
        if not raw:
            # Без пути файловый инструмент берёт рабочую папку — а в ней каталог данных.
            raw = [str(base) if base else "."]
        roots = self._protected_roots()
        for item in raw:
            p = _resolve(item, base)
            if p is None:
                return _refusal(self.access, f"{tool_name}: путь не разобран")
            if any(part.lower() in _PROTECTED_DIR_NAMES or part.lower().startswith("koan.db")
                   for part in p.parts):
                return _refusal(self.access, f"{tool_name}: папка ключей или личных данных")
            for root in roots:
                if _within(p, root) or _within(root, p):
                    return _refusal(self.access, f"{tool_name}: каталог данных Koan")
        return None

    def _check(self, tool_name: str, kwargs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        a = self.access
        if tool_name in ENTITY_READ_TOOLS or tool_name in ENTITY_WRITE_TOOLS:
            type_id = kwargs.get("type")
            if not type_id:
                return _refusal(a, f"{tool_name} без типа")
            ok = a.can_write(type_id) if tool_name in ENTITY_WRITE_TOOLS else a.can_read(type_id)
            if not ok:
                mode = "запись" if tool_name in ENTITY_WRITE_TOOLS else "чтение"
                return _refusal(a, f"{mode} типа '{normalize_type(type_id)}'")
            return None
        if tool_name in CREDENTIAL_TOOLS:
            if a.created:
                return _refusal(a, "ключи (созданный Koan инструмент)")
            if tool_name == "credential_list":
                return None  # ответ фильтруется по списку
            if not a.can_credential(kwargs.get("service")):
                return _refusal(a, f"ключ сервиса '{kwargs.get('service') or ''}'")
            return None
        if a.created and tool_name in CREATED_DENIED_TOOLS:
            return _refusal(a, f"{tool_name} (созданный Koan инструмент)")
        if a.created and tool_name in FILE_TOOLS:
            return self._file_refusal(tool_name, kwargs)
        return None

    # ── вызов ──

    def call(self, tool_name: str, **kwargs) -> dict:
        refused = self._check(tool_name, kwargs)
        if refused is not None:
            return refused
        result = self.__shared.call(tool_name, **kwargs)
        if not isinstance(result, dict) or not result.get("success"):
            return result
        if tool_name == "entity_type_list":
            types = result.get("types")
            if isinstance(types, list):
                kept = [t for t in types
                        if self.access.can_read(t.get("type") if isinstance(t, dict) else t)]
                result = dict(result, types=kept)
        elif tool_name == "credential_list":
            services = result.get("services")
            if isinstance(services, list):
                kept = [s for s in services if isinstance(s, dict)
                        and self.access.can_credential(s.get("service"))]
                result = dict(result, services=kept, count=len(kept))
        return result

    # ── те же хелперы, что у общего моста ──

    def entity_add(self, type: str, title: str, description: str = "", data: dict = None, **kw) -> dict:
        args = {"type": type, "title": title}
        if description:
            args["description"] = description
        if data:
            args["data"] = data
        args.update(kw)
        return self.call("entity_add", **args)

    def entity_update(self, type: str, id: str, **kw) -> dict:
        return self.call("entity_update", type=type, id=id, **kw)

    def entity_list(self, type: str, **kw) -> dict:
        return self.call("entity_list", type=type, **kw)

    def entity_search(self, type: str, query: str, **kw) -> dict:
        return self.call("entity_search", type=type, query=query, **kw)

    def entity_detail(self, type: str, id: str, **kw) -> dict:
        return self.call("entity_detail", type=type, id=id, **kw)

    def entity_remove(self, type: str, id: str, **kw) -> dict:
        return self.call("entity_remove", type=type, id=id, **kw)

    def read_file(self, path: str, **kw) -> dict:
        return self.call("read_file", path=path, **kw)

    def write_file(self, path: str, content: str, **kw) -> dict:
        return self.call("write_file", path=path, content=content, **kw)

    def memory_recall(self, query: str = "", **kw) -> dict:
        return self.call("memory_recall", query=query, **kw)

    def grep(self, pattern: str, **kw) -> dict:
        return self.call("grep", pattern=pattern, **kw)

    def find(self, pattern: str, **kw) -> dict:
        return self.call("find", pattern=pattern, **kw)

    def net_http(self, url: str, **kw) -> dict:
        return self.call("net_http", url=url, **kw)

    def shell(self, command: str, **kw) -> dict:
        return self.call("shell", command=command, **kw)

    def credential_get(self, name: str, **kw) -> dict:
        return self.call("credential_get", service=name, **kw)

    def credential_resolve(self, ref_or_service: str) -> str:
        if not self.access.can_credential(ref_or_service):
            return ""
        return self.__shared.credential_resolve(ref_or_service)

    def credential_resolve_extra(self, ref_or_service: str) -> dict:
        if not self.access.can_credential(ref_or_service):
            return {}
        return self.__shared.credential_resolve_extra(ref_or_service)

    def get_data_root(self):
        if self.access.created:
            return None
        return self.__shared.get_data_root()

    @property
    def tools(self) -> list:
        names = set(getattr(self.__shared, "ALLOWED_TOOLS", ()))
        if self.access.created:
            names -= CREDENTIAL_TOOLS | CREATED_DENIED_TOOLS
        return sorted(names)


def scoped(shared: Any, access: ToolAccess) -> Optional[ScopedKoanBridge]:
    return None if shared is None else ScopedKoanBridge(shared, access)


def manager_access(type_id: str, layer: str) -> Optional[ToolAccess]:
    """Список созданного менеджера сущностей: только свой тип. Базовому — None (общий мост)."""
    if layer != LAYER_CREATED:
        return None
    return ToolAccess.declare(f"manager:{type_id}", {"write": [type_id]}, created=True)


def scope_callable(fn: Callable, access: ToolAccess) -> Callable:
    """Обернуть хук или инструмент менеджера: аргумент `koan` заменяется суженным мостом."""
    def wrapped(*args, **kwargs):
        if kwargs.get("koan") is not None:
            kwargs["koan"] = scoped(kwargs["koan"], access)
        return fn(*args, **kwargs)
    wrapped.__name__ = getattr(fn, "__name__", "scoped")
    wrapped.__wrapped__ = fn
    return wrapped


# ── Проверка кода созданного инструмента ──

_CREATED_FORBIDDEN = [
    # Прямой путь к хранилищам мимо моста.
    (re.compile(r"\bsqlite3\b"), "sqlite3 — прямой доступ к базе Koan"),
    (re.compile(r"^\s*(from|import)\s+[\w.]*\bcredentials\b|"
                r"\b(credential_key|credential_tools|credential_store|keyring|win32crypt)\b", re.M),
     "модуль хранилища ключей"),
    (re.compile(r"_credentials|\bkoan\.db\b|\bvault\.enc\b|\bkey\.key\b"), "файлы ключей или базы"),
    (re.compile(r"\bos\s*\.\s*(popen|open|exec\w*|spawn\w*|startfile)\b"), "os.popen/os.open/os.exec"),
    (re.compile(r"\bio\s*\.\s*open\b|\bcodecs\s*\.\s*open\b|\bbuiltins\b"), "файловый open в обход моста"),
    (re.compile(r"\b(subprocess|ctypes|importlib|pathlib|shutil|socket|multiprocessing)\b"),
     "модуль процесса, файлов или импорта"),
    (re.compile(r"\b(eval|exec|compile|__import__|getattr|setattr|delattr|vars|globals|locals)\s*\("),
     "динамический доступ к атрибутам или коду"),
    (re.compile(r"(?<!url)\bopen\s*\("), "open() — файлы только через мост"),
    # Внутренности моста и интроспекция объектов.
    (re.compile(r"\.\s*_[A-Za-z]"), "закрытые атрибуты (._имя)"),
    (re.compile(r"__(?!(init|name|main|repr|str|eq|len|iter|next|enter|exit|doc)__)\w+__"),
     "служебные атрибуты (__имя__)"),
]


def _plugin_sources(path: Path) -> Iterable[Path]:
    if path.is_dir():
        yield from sorted(p for p in path.rglob("*.py") if "__pycache__" not in p.parts)
    else:
        yield path


def created_text_violations(text: str) -> List[str]:
    """Чем текст кода созданного инструмента обходит мост."""
    return [label for rx, label in _CREATED_FORBIDDEN if rx.search(text or "")]


def created_code_violations(path: Path) -> List[str]:
    """Чем код созданного инструмента обходит мост. Пустой список — можно загружать."""
    found: List[str] = []
    for src in _plugin_sources(Path(path)):
        try:
            text = src.read_text(encoding="utf-8")
        except Exception as e:
            found.append(f"{src.name}: не прочитан ({type(e).__name__})")
            continue
        found.extend(f"{src.name}: {label}" for label in created_text_violations(text))
    return found
