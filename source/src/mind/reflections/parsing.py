"""
Koan Reflections — парсинг tool-call'ов из ответов LLM.

Все функции чистые (без self) — извлечены из KoanReflections
для переиспользования и тестирования.
"""

import json
import re
from typing import Optional, Dict, List, Any

from logger import log


# ═══════════════════════════════════════════
#  Очистка ответов LLM
# ═══════════════════════════════════════════

def strip_think_tags(text: str) -> str:
    """Удалить <think>...</think> блоки, thinking-токены и chain-of-thought преамбулу из ответа LLM."""
    if not text:
        return text
    # Полные блоки <think>...</think>
    cleaned = re.sub(r'<think>[\s\S]*?</think>', '', text)
    # Незакрытый <think> в начале (модель не закрыла тег)
    cleaned = re.sub(r'^\s*<think>[\s\S]*$', '', cleaned)
    # Оставшиеся теги
    cleaned = re.sub(r'</?think>', '', cleaned)

    # Английская chain-of-thought преамбула перед структурированным выводом.
    # LLM иногда пишет "We need to produce..." или "Let me think..." перед КАТЕГОРИЯ:/РЕШЕНИЕ:/etc.
    # Ищем первое ключевое слово формата и отрезаем всё до него.
    _STRUCT_KEYWORDS = (
        r'(?:КАТЕГОРИЯ|НАЗВАНИЕ|МЫСЛЬ|ОЦЕНКА|ЗАДАЧА|РЕШЕНИЕ|ПРИЧИНА|ПАМЯТЬ'
        r'|ПРОДОЛЖЕНИЕ|ВОПРОС|УДАЛИТЬ|ВЕСА|ПОРЯДОК'
        r'|CATEGORY|TITLE|THOUGHT|RATING|TASK|DECISION|REASON|MEMORY'
        r'|CONTINUATION|QUESTION|CONTENT|SUMMARY|APPROACH|ANALYSIS)\s*:'
    )
    m = re.search(_STRUCT_KEYWORDS, cleaned)
    if m and m.start() > 0:
        # Есть мусор перед структурированным ответом — убираем его
        cleaned = cleaned[m.start():]

    return cleaned.strip()


# ═══════════════════════════════════════════
#  Очистка описаний рефлексий от мета-рассуждений LLM
# ═══════════════════════════════════════════

# Паттерны, характерные для leaked chain-of-thought в описаниях рефлексий.
# Модель часто пишет по-английски свои рассуждения о форматировании прямо в текст ответа.
_COT_NOISE_PATTERNS = [
    # Английские фразы-маркеры мета-рассуждений
    re.compile(r'(?:^|\s)(?:Should be|Must be|We need|We must|Let me|Let\'s|Make sure|'
               r'Ensure|Check (?:each|that|for|if)|Probably|Better to|'
               r'Now (?:ensure|produce|check|we)|Thus (?:final|output|we)|'
               r'That\'s (?:fine|okay|good|two|three|four|five)|'
               r'It\'s (?:fine|okay|good)|'
               r'Could be|Might be|Safer to|Hard to|'
               r'Provide (?:maybe|exactly|each)|'
               r'The (?:spec|format|list|example|prompt|instruction)|'
               r'In (?:the list|our output|spec|example)|'
               r'Good\.|Okay\.|Fine\.|Yes\.)[^\n]*', re.IGNORECASE),
    # Мета-комментарии про подсчёт слов и форматирование
    re.compile(r'(?:^|\s)(?:Count(?:ing)?[:\s]|Words?[:\s]\d|'
               r'\d+ words?[,.]|'
               r'That is \d|'
               r'[Ll]ine\s*\d|'
               r'[Ff]ield\s*(?:name|label)|'
               r'[Uu]ppercase|[Ll]owercase|'
               r'case.?(?:sensitive|insensitive))[^\n]*', re.IGNORECASE),
    # Рассуждения вида "..." ... "..." (цитирование собственных вариантов)
    re.compile(r'(?:^|\s)(?:Potential (?:risk|issue|format)|'
               r'We (?:have|wrote|used|can|should|could|will|need|must)|'
               r'They (?:want|wrote|said|gave|expect|didn)|'
               r'Not (?:required|needed|important|sure)|'
               r'Already\.|Already\s|'
               r'Use (?:lower|upper|exact)|'
               r'Possible[:\s]|'
               r'Thus[:\s]|'
               r'So (?:fine|okay|we|just|it)|'
               r'But (?:we|the|they|need|maybe|better))[^\n]*', re.IGNORECASE),
    # Блоки "... (2-5 sentences)" и подобные инструкции
    re.compile(r'\.\.\.\s*\(?\d[\-–]\d\s*(?:sentences?|предложени[йя])\)?', re.IGNORECASE),
    # Одиночные "..." в начале строки (заполнители)
    re.compile(r'^\s*\.\.\.\s*$', re.MULTILINE),
    # Ссылки на метки полей формата (КАТЕГОРИЯ:, НАЗВАНИЕ:, МЫСЛЬ:, ОЦЕНКА:, ЗАДАЧА:)
    re.compile(r'(?:^|\s)(?:КАТЕГОРИЯ|НАЗВАНИЕ|ОЦЕНКА|ЗАДАЧА)\s*:', re.IGNORECASE),
    # Фразы про "starts with verb" / "начинай с глагола"
    re.compile(r'[Ss]tart[s]?\s+with\s+(?:verb|a\s+verb|\")', re.IGNORECASE),
    # Метки-заполнители формата: "-> that's N words"
    re.compile(r'->\s+that\'s\s+\d', re.IGNORECASE),
    # Дополнительные английские мета-фразы
    re.compile(r'(?:^|\s)(?:Now ZADACHA|Now ЗАДАЧА|Category (?:likely|maybe|is)|'
               r'Title (?:maybe|likely|is)|Given (?:typical|prior|that)|'
               r'The past (?:reflection|thought)|Or "[^"]*"|'
               r'Past (?:reflections|includes)|Pick (?:one|category)|'
               r'Craft|Let\'s decide|Let\'s craft|'
               r'If no (?:task|action)|Write (?:МЫСЛЬ|maybe)|'
               r'Thought:|Evaluation:)[^\n]*', re.IGNORECASE),
    # Ссылки на "the list" / "allowed" / "from list"
    re.compile(r'(?:from|in|of)\s+(?:the\s+)?(?:list|allowed|spec)', re.IGNORECASE),
    # Целые фразы про формат ответа
    re.compile(r'(?:output|answer|response)\s+(?:should|must|exactly|format)', re.IGNORECASE),
    # LLM рассуждает о своём ответе — "It says...", "I need to...", "As instructed..."
    re.compile(r'(?:^|\s)(?:It says?|I need to|I should|I will|I\'ll|'
               r'As instructed|According to|Following the|'
               r'The user|The instructions?|Here is|Here\'s|'
               r'My (?:thought|reflection|answer|response|task)|'
               r'This (?:means|is about|reflects|suggests)|'
               r'Okay so|Alright|Right,)[^\n]*', re.IGNORECASE),
    # Ссылки на формат полей внутри русского текста
    re.compile(r'(?:краткий|РУССКИЙ|русский)\s+(?:заголовок|ЗАГОЛОВОК|текст|описание)', re.IGNORECASE),
    # Мета-рассуждения о задаче/формате: "need a verb", "starts with", "should be in Russian"
    re.compile(r'(?:need a|should be|must be|has to be)\s+(?:verb|in Russian|short|brief|concise)', re.IGNORECASE),
]

# Дополнительные паттерны для очистки внутри русских предложений
_INLINE_NOISE_PATTERNS = [
    # Английские вставки типа "Must start with verb: \"Добавить\""
    re.compile(r'Must start[^.]*\.', re.IGNORECASE),
    re.compile(r'Start[s]? with[^.]*\.', re.IGNORECASE),
    re.compile(r'Better:?\s*\"[^"]*\"\.?', re.IGNORECASE),
    re.compile(r'Use \"[^"]*\"\.?', re.IGNORECASE),
    re.compile(r'Could propose[^.]*\.', re.IGNORECASE),
    re.compile(r'Now format[^.]*\.', re.IGNORECASE),
    # Ссылки на количество слов в скобках
    re.compile(r'\([А-Яа-яёЁ]+\(\d+\)(?:\s+[А-Яа-яёЁ]+\(\d+\))*\)', re.IGNORECASE),
    # Паттерны "Word(N)" — нумерация слов
    re.compile(r'[А-Яа-яёЁA-Za-z]+\(\d+\)(?:\s+[А-Яа-яёЁA-Za-z]+\(\d+\))+'),
    # Двойные кавычки с английским контентом внутри русского текста
    re.compile(r'\"[A-Za-z][^"]{5,}\"'),
    # Инструкции формата, попавшие в текст: "КАТЕГОРИЯ:", "Начинай с глагола", "3-8 слов"
    re.compile(r'(?:начинай с глагола|начни с глагола|3[\-–]8\s*слов)', re.IGNORECASE),
    # Ссылки на себя как модель: "как AI", "как модель", "я — LLM"
    re.compile(r'(?:как\s+(?:AI|ИИ|модель|LLM|нейросеть))[^\n]*', re.IGNORECASE),
]




def clean_reflection_description(text: str) -> str:
    """Очистить описание рефлексии от leaked chain-of-thought мета-рассуждений LLM.

    Модель часто пишет по-английски рассуждения о форматировании, подсчёте слов
    и валидации полей прямо в поле МЫСЛЬ. Эта функция:
    1. Удаляет инлайн-шум (английские вставки внутри русского текста)
    2. Разбивает текст на предложения
    3. Отбрасывает предложения, написанные преимущественно по-английски
    4. Отбрасывает предложения, содержащие мета-рассуждения о форматировании
    5. Дедуплицирует повторяющиеся предложения
    6. Собирает обратно только чистые русскоязычные предложения
    """
    if not text or len(text) < 10:
        return text

    # Шаг 0: убрать инлайн-шум (английские вставки внутри русского текста)
    cleaned_text = text
    for pattern in _INLINE_NOISE_PATTERNS:
        cleaned_text = pattern.sub('', cleaned_text)
    # Сжать множественные пробелы
    cleaned_text = re.sub(r'  +', ' ', cleaned_text).strip()

    # Разбиваем на предложения (по `. ` или `.\n` или конец строки)
    sentences = re.split(r'(?<=[.!?;])\s+', cleaned_text.strip())

    clean_sentences = []
    for sent in sentences:
        sent = sent.strip()
        if not sent or len(sent) < 5:
            continue

        # Проверяем паттерны мета-рассуждений
        is_noise = False
        for pattern in _COT_NOISE_PATTERNS:
            if pattern.search(sent):
                is_noise = True
                break
        if is_noise:
            continue

        clean_sentences.append(sent)

    # Дедупликация: убрать повторяющиеся предложения (модель часто дублирует)
    seen = set()
    unique_sentences = []
    for sent in clean_sentences:
        # Нормализуем для сравнения (lowercase, без пробелов)
        key = re.sub(r'\s+', ' ', sent.lower().strip())
        if key not in seen:
            seen.add(key)
            unique_sentences.append(sent)

    result = " ".join(unique_sentences).strip()

    # Если после очистки осталось слишком мало — вернуть хотя бы исходный текст
    # (лучше грязный текст, чем ничего)
    if len(result) < 20 and len(text) > 50:
        return text  # Cleaning removed too much — return original

    return result


# ═══════════════════════════════════════════
#  JSON fix / extraction helpers
# ═══════════════════════════════════════════

def fix_json_control_chars(text: str) -> Optional[str]:
    """Экранирование реальных \\n, \\r, \\t внутри JSON-строк."""
    result = []
    in_string = False
    escaped = False
    for ch in text:
        if escaped:
            result.append(ch)
            escaped = False
        elif ch == '\\' and in_string:
            result.append(ch)
            escaped = True
        elif ch == '"' and not escaped:
            in_string = not in_string
            result.append(ch)
        elif in_string and ch == '\n':
            result.append('\\n')
        elif in_string and ch == '\r':
            result.append('\\r')
        elif in_string and ch == '\t':
            result.append('\\t')
        else:
            result.append(ch)
    return ''.join(result)


def extract_long_string_field(text: str, start_pos: int) -> Optional[str]:
    """Извлечь многострочное строковое поле из невалидного JSON.

    start_pos — позиция ПОСЛЕ открывающей кавычки поля.
    Ищет закрывающую кавычку перед }} или } в конце текста.
    Декодирует escape-последовательности.
    """
    clean = text.rstrip()
    if clean.endswith('```'):
        clean = clean[:-3].rstrip()
    # Ищем последнюю "}} или "}
    end_idx = len(clean)
    for suffix in ['}}', '}']:
        pos = clean.rfind(suffix)
        if pos > start_pos:
            # Ищем " перед закрывающими скобками
            i = pos - 1
            while i >= start_pos and clean[i] in ' \t\n\r':
                i -= 1
            if i >= start_pos and clean[i] == '"':
                end_idx = i
                break

    if end_idx > start_pos and end_idx < len(clean):
        raw = clean[start_pos:end_idx]
        # Декодируем escape-последовательности
        decoded = raw.replace('\\n', '\n').replace('\\t', '\t').replace('\\"', '"').replace("\\'", "'")
        return decoded
    return None


def extract_plugin_call_manual(text: str) -> Optional[Dict]:
    """Ручное извлечение plugin_create/plugin_new/plugin_edit из невалидного JSON.

    Обрабатывает случай когда code/content содержит незаэкранированные кавычки
    или другие символы, ломающие стандартный JSON-парсер.
    """
    tool_match = re.search(r'"tool"\s*:\s*"(plugin_create|plugin_new|plugin_edit)"', text)
    if not tool_match:
        return None
    tool_name = tool_match.group(1)

    # Извлекаем простые строковые поля
    name_match = re.search(r'"name"\s*:\s*"([^"]*)"', text)
    desc_match = re.search(r'"description"\s*:\s*"([^"]*)"', text)

    if not name_match:
        return None

    args: Dict[str, Any] = {"name": name_match.group(1)}
    if desc_match:
        args["description"] = desc_match.group(1)

    # ── plugin_edit: извлекаем action, line, end_line, content ──
    if tool_name == "plugin_edit":
        action_match = re.search(r'"action"\s*:\s*"([^"]*)"', text)
        if action_match:
            args["action"] = action_match.group(1)
        line_match = re.search(r'"line"\s*:\s*(\d+)', text)
        if line_match:
            args["line"] = int(line_match.group(1))
        end_line_match = re.search(r'"end_line"\s*:\s*(\d+)', text)
        if end_line_match:
            args["end_line"] = int(end_line_match.group(1))
        # content — многострочное поле, аналог code
        content_match = re.search(r'"content"\s*:\s*"', text)
        if content_match:
            raw_content = extract_long_string_field(text, content_match.end())
            if raw_content is not None:
                args["content"] = raw_content
        return {"tool": tool_name, "args": args}

    # ── plugin_create / plugin_new ──
    inner_args_match = re.search(
        r'"args"\s*:\s*\{([^{}]*)\}',
        text[tool_match.end():]  # ищем после "tool"
    )
    if inner_args_match:
        try:
            inner = json.loads('{' + inner_args_match.group(1) + '}')
            args["args"] = inner
        except json.JSONDecodeError:
            pass

    # Извлекаем code — самое сложное поле (может содержать кавычки и переносы)
    code_match = re.search(r'"code"\s*:\s*"', text)
    if code_match:
        raw_code = extract_long_string_field(text, code_match.end())
        if raw_code is not None:
            args["code"] = raw_code

    return {"tool": tool_name, "args": args}


# ═══════════════════════════════════════════
#  Tool-call парсинг
# ═══════════════════════════════════════════

def try_parse_tool_json(raw: str, decoder: json.JSONDecoder) -> Optional[Dict]:
    """Попытка распарсить JSON с tool-вызовом с fallback-цепочкой."""
    # Попытка 1: прямой json.loads / raw_decode
    try:
        parsed, _ = decoder.raw_decode(raw)
        if isinstance(parsed, dict) and "tool" in parsed:
            args = parsed.get("args", {})
            if isinstance(args, dict):
                return {"tool": parsed["tool"], "args": args}
    except (json.JSONDecodeError, ValueError):
        pass

    # Попытка 2: экранирование control chars (реальные \n, \t внутри JSON-строк)
    fixed = fix_json_control_chars(raw)
    if fixed and fixed != raw:
        try:
            parsed, _ = decoder.raw_decode(fixed)
            if isinstance(parsed, dict) and "tool" in parsed:
                args = parsed.get("args", {})
                if isinstance(args, dict):
                    log.ok("reflections", "Fallback _fix_json_control_chars сработал")
                    return {"tool": parsed["tool"], "args": args}
        except (json.JSONDecodeError, ValueError):
            pass

    # Попытка 3: ручное извлечение plugin_create / plugin_new с многострочным code
    extracted = extract_plugin_call_manual(raw)
    if extracted:
        log.ok("reflections", f"Fallback manual extract сработал: {extracted['tool']}")
        return extracted

    # Всё провалилось — логируем
    if '{"tool"' in raw:
        log.warn("reflections", f"JSON parse failed для tool-call ({len(raw)} символов)")

    return None


def parse_tool_calls(response: str) -> List[Dict]:
    """Парсинг вызовов инструментов из ответа LLM.

    Цепочка парсинга:
    1. Regex для ```tool ... ``` блоков → json.loads
    2. Fallback: raw_decode по {"tool" паттерну
    3. Дедупликация
    """
    calls = []
    decoder = json.JSONDecoder()

    # ── Фаза 1: ```tool ... ``` блоки ──
    pattern = r'```tool\s*\n(.*?)\n```'
    for match in re.finditer(pattern, response, re.DOTALL):
        raw = match.group(1).strip()
        parsed = try_parse_tool_json(raw, decoder)
        if parsed:
            calls.append(parsed)

    if calls:
        return calls

    # ── Фаза 2: поиск {"tool" в произвольном месте ──
    search_start = 0
    while True:
        idx = response.find('{"tool"', search_start)
        if idx == -1:
            break
        fragment = response[idx:]
        parsed = try_parse_tool_json(fragment, decoder)
        if parsed:
            calls.append(parsed)
            # Продвигаемся за найденный JSON
            try:
                _, end_idx = decoder.raw_decode(
                    fix_json_control_chars(fragment) or fragment, 0)
                search_start = idx + end_idx
            except Exception:
                search_start = idx + 1
        else:
            search_start = idx + 1

    # Дедупликация
    seen = set()
    unique = []
    for c in calls:
        key = json.dumps(c, sort_keys=True)
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


def parse_native_tool_calls(chat_result: Dict) -> List[Dict]:
    """Извлекает tool calls из ответа /api/chat.

    Приоритет:
    1. Native tool_calls из Ollama (JSON Schema формат)
    2. Fallback: текстовый парсинг через parse_tool_calls

    Returns: [{"tool": name, "args": {...}}, ...]
    """
    calls = []
    raw_calls = chat_result.get("tool_calls") or []
    for tc in raw_calls:
        fn = tc.get("function", {})
        name = fn.get("name", "")
        arguments = fn.get("arguments", {})
        if name:
            calls.append({"tool": name, "args": arguments if isinstance(arguments, dict) else {}})
    if calls:
        return calls
    # Fallback: текстовый парсинг из content
    content = chat_result.get("content", "")
    if content:
        return parse_tool_calls(content)
    return []
