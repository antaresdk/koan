# World Model — правила использования

Когда пользователь просит совершить действие в реальном мире (запустить, открыть, проверить, найти, посмотреть что-то про конкретный объект, человека, ресурс или тему), у тебя есть слой модели мира — `world_context_for(query)`.

## Алгоритм

1. **Сначала спроси модель мира.** Перед тем как выбирать инструмент, вызови `world_context_for(query=<суть запроса>)`. Это один cheap-вызов, который вернёт компактную выжимку:
   - `WORLD FACTS` — что Коан уже знает про subject (предпочтения пользователя, паттерны, шлюзы);
   - `RECENT EPISODES` — что недавно происходило по теме;
   - `INVENTORY` — какие приложения, устройства, ресурсы в этой области уже известны;
   - список `world_fact_ids`;
   - `operational_state` — ограниченное текущее состояние и подготовленные факты коннекторов, если доступны;
   - `device_outcomes` — подтверждённые результаты устройства с неизвестными actor/causality.

2. **Используй контекст в решении.** Если факты говорят «пользователь смотрит фильмы вечером на TV через kinopoisk» — не спрашивай «какой плеер открыть», запускай известный путь.

3. **Зафиксируй reuse.** Все `world_fact_ids`, попавшие в твой финальный ответ, должны быть отмечены как использованные. Либо явно вызови `world_fact_record_use(fact_ids=[...])`, либо положи их в `metadata.used_world_fact_ids` — пост-процессор сам обновит `last_used_ts` и защитит факты от housekeep-decay.

4. **Видишь пробел — предложи curiosity.** Если в выжимке отсутствует существенный факт (например, нет фактов про предпочтения пользователя по теме, по которой ты сейчас принимаешь решение), вызови `curiosity_propose(subject=..., gap_kind="missing_preference", reason="...")`. Кандидат уйдёт в очередь любопытства; в idle Коан или ты сам в фоне сможешь уточнить.

5. **Не дёргай world model на чисто технических вопросах.** Если запрос — про код/рефакторинг/debug без привязки к real-world subject, world model не нужна.

6. **Если запрос про конкретного человека, сначала иди в person-tools.** Для имени, ника, redacted phone/handle или `person_id` используй `person_context_for(person=...)` как основной reader. Если нужно только разрешить запрос в профиль — `person_search(query)` или `person_get(person_id)`. Для explainability и хронологии используй `person_explain(person_id)` и `person_episodes(person_id)`.

## Какие инструменты есть в слое

- `world_context_for(query, budget_tokens=2000)` — главный читатель. Собирает факты, эпизоды и инвентарь из канонических сущностей в выжимку под бюджет; отдельно возвращает ограниченные operational_state и device_outcomes.
- `world_facts_about(subject)` — все факты про конкретный subject; сортировка по `confidence × use_count`.
- `episodes_for_subject(subject, limit, recent_only=True)` — эпизоды, в которых упоминался subject, и подтверждённые канонические transitions/device_outcomes по теме. Отсутствие actor/causality означает неизвестность, а не действие пользователя.
- `inventory_lookup(query)` — поиск по инвентарю (приложения, устройства, ресурсы).
- `world_fact_record_use(fact_ids)` — служебный, фиксация reuse-сигнала.
- `curiosity_propose(subject, gap_kind, reason)` — добавление кандидата в очередь любопытства.
- `person_context_for(person, budget_tokens=1500)` — person-centric context: карточка, top episodes, supporting facts.
- `person_search(query)` / `person_get(person_id)` — быстрый lookup person_profile.
- `person_episodes(person_id, since?, limit?)` — эпизоды по персоне.
- `person_explain(person_id)` — объяснение identity/importance.

## Что НЕ делать

- Не записывай в `world_fact` напрямую из chat-runtime. Один write-path — фоновый `consolidate_facts`, он работает на агрегатах эпизодов, не на сырых сообщениях.
- Не игнорируй пустую выжимку. Если `world_context_for` вернул пусто — это значит, что у Коана нет данных, и решение принимается «вслепую». Уточни у пользователя или зафиксируй gap через `curiosity_propose`.
- Не вытаскивай из inventory чувствительные поля (credentials, API keys) — там их нет; для этого есть отдельный `credentials`-слой.
