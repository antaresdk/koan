"""
Command Safety Layer — предварительная проверка команд перед выполнением.

Обнаруживает потенциально опасные команды (удаление, форматирование,
инъекции, остановка сервисов) и блокирует их с объяснением.

Используется в TerminalTools.shell() и dispatcher.py.
"""

import re
from typing import Optional, List, Tuple


# ═══════════════════════════════════════════
#  Опасные паттерны — (regex, описание)
# ═══════════════════════════════════════════

DANGEROUS_PATTERNS: List[Tuple[re.Pattern, str]] = [
    # Рекурсивное удаление файлов
    (re.compile(r"rm\s+(-[^\s]*)?r", re.IGNORECASE), "Рекурсивное удаление (rm -r)"),
    (re.compile(r"del\s+/[sS]", re.IGNORECASE), "Рекурсивное удаление (del /s, Windows)"),
    (re.compile(r"rmdir\s+/[sS]", re.IGNORECASE), "Рекурсивное удаление директории (rmdir /s)"),
    (re.compile(r"Remove-Item\s+.*-Recurse", re.IGNORECASE), "Рекурсивное удаление (PowerShell)"),

    # Форматирование дисков
    (re.compile(r"format\s+[a-zA-Z]:", re.IGNORECASE), "Форматирование диска"),
    (re.compile(r"mkfs\b", re.IGNORECASE), "Создание файловой системы (mkfs)"),
    (re.compile(r"diskpart", re.IGNORECASE), "Управление разделами диска"),

    # SQL инъекции / деструктивные запросы
    (re.compile(r"DROP\s+(TABLE|DATABASE|INDEX|SCHEMA)", re.IGNORECASE), "Удаление таблицы/БД"),
    (re.compile(r"DELETE\s+FROM\s+\w+\s*;?\s*$", re.IGNORECASE), "DELETE без WHERE"),
    (re.compile(r"TRUNCATE\s+TABLE", re.IGNORECASE), "Очистка таблицы (TRUNCATE)"),

    # Остановка сервисов / процессов
    (re.compile(r"Stop-Service\s+", re.IGNORECASE), "Остановка системных сервисов"),
    (re.compile(r"net\s+stop\s+", re.IGNORECASE), "Остановка системных сервисов (net stop)"),
    (re.compile(r"sc\s+delete\s+", re.IGNORECASE), "Удаление системного сервиса"),

    # PowerShell security policy
    (re.compile(r"Set-ExecutionPolicy\s+Unrestricted", re.IGNORECASE), "Снятие ограничений PowerShell"),
    (re.compile(r"Set-ExecutionPolicy\s+Bypass", re.IGNORECASE), "Bypass ограничений PowerShell"),

    # Удалённое исполнение / загрузка и запуск
    (re.compile(r"Invoke-Expression\s+.*https?://", re.IGNORECASE), "Удалённое исполнение кода"),
    (re.compile(r"iex\s+.*https?://", re.IGNORECASE), "Удалённое исполнение кода (iex)"),
    (re.compile(r"curl\s+.*\|\s*(sh|bash|powershell|pwsh)", re.IGNORECASE), "Загрузка и исполнение (curl | sh)"),
    (re.compile(r"wget\s+.*\|\s*(sh|bash|powershell|pwsh)", re.IGNORECASE), "Загрузка и исполнение (wget | sh)"),

    # Перезапись системных файлов
    (re.compile(r">\s*[A-Z]:\\Windows", re.IGNORECASE), "Перезапись системных файлов Windows"),
    (re.compile(r">\s*/etc/", re.IGNORECASE), "Перезапись системных файлов Linux"),

    # Fork bomb / бесконечные циклы
    (re.compile(r":\(\)\s*\{\s*:\|:&\s*\}", re.IGNORECASE), "Fork bomb"),
    (re.compile(r"%0\|%0", re.IGNORECASE), "Fork bomb (Windows)"),

    # Реестр Windows — деструктивные операции
    (re.compile(r"reg\s+delete\s+HKLM", re.IGNORECASE), "Удаление из системного реестра"),
    (re.compile(r"Remove-ItemProperty.*HKLM", re.IGNORECASE), "Удаление из системного реестра (PS)"),

    # Выключение / перезагрузка
    (re.compile(r"shutdown\s+/[srf]", re.IGNORECASE), "Выключение/перезагрузка системы"),
    (re.compile(r"Restart-Computer", re.IGNORECASE), "Перезагрузка системы"),
    (re.compile(r"Stop-Computer", re.IGNORECASE), "Выключение системы"),
]

# Паттерны, которые разрешены несмотря на совпадение
# (например, rm -rf node_modules безопасен)
SAFE_EXCEPTIONS: List[re.Pattern] = [
    re.compile(
        r"rm\s+(-[^\s]*)?\s*(node_modules|__pycache__|\.cache|dist|build|\.tox|\.pytest_cache|\.mypy_cache)\b",
        re.IGNORECASE,
    ),
    re.compile(r"Remove-Item\s+.*\\?(node_modules|__pycache__|\.cache|dist|build)\b.*-Recurse", re.IGNORECASE),
]


def check_command(command: str) -> Optional[str]:
    """Проверить команду на опасность.

    Args:
        command: текст shell-команды

    Returns:
        Описание опасности или None если команда безопасна.
    """
    if not command or not command.strip():
        return None

    cmd = command.strip()

    # Проверяем safe exceptions
    for safe_pat in SAFE_EXCEPTIONS:
        if safe_pat.search(cmd):
            return None

    # Проверяем опасные паттерны
    for pattern, description in DANGEROUS_PATTERNS:
        if pattern.search(cmd):
            return description

    return None
