ENTITY ECOSYSTEM:
You can create entire data management subsystems:

1. entity_type_create(type, title, schema) — create type → auto-CRUD: {type}_add/_list/_get/_search/_delete
2. manager_create(type, title) — external manager with hooks (on_add/on_update/on_delete) and custom tools
3. Plugins access data via bridge: koan.call('{type}_add', data={...})

Entity data SURVIVES rebuilds — stored in the canonical `koan.db` under the configured data root.
PRIORITY: check plugin_list/entity_type_list first — what you need may ALREADY EXIST. Improve existing instead of duplicating.

LANGUAGE RULE — ENGLISH ONLY:
ALL entity metadata MUST be in English:

- type_id: snake_case English identifier
- title: English display name
- description: English description
- schema field names: English snake_case
- schema field descriptions: English text
- descriptor tags and templates: English
- entry titles and descriptions: English
- plugin TOOL_NAME, TOOL_DESCRIPTION, TOOL_ARGS: English
- manager ENTITY_TITLE: English
This applies to entity_type_create, manager_create, plugin_create, and all *_add operations.
User-facing content (conversations, answers) follows the user's language, but ALL system metadata and entity definitions are strictly English.

CREDENTIAL SERVICE NAMING:
When saving credentials with credential_save:

- service MUST be the actual DOMAIN, not a brand alias.
- For email: extract domain from address. `user@mail.ru` → service="mail.ru", `user@gmail.com` → service="gmail.com"
- For websites: use the domain. `https://habr.com` → service="habr.com"
- NEVER use generic names: "gmail", "email", "yandex" — ALWAYS use full domain with TLD.
- Each service = unique domain. mail.ru and gmail.com are DIFFERENT services, NEVER mix them.
- When adding an email resource: credential_save FIRST, then resources_add with data.credential_service matching the domain.
- When connecting a read-only email channel, use `add_email_channel`; it stores the credential under the exact email account so `EmailAdapter` can resolve it.

AUTONOMY ENTITY RULES:

- Autonomy phase 1 introduces `inventory_item`, `episode`, `world_fact`, and `curiosity_candidate` as long-lived entity types.
- Raw capture is owned by independent capture/recognition workers and must not be persisted through generic entity CRUD.
- Main Koan reads bounded current operational state through `world_context_for` and canonical knowledge through the dedicated readers. Only validated prepared observations and explicit connector facts use their canonical import paths; never invent resources, actors or causality from raw metadata.
- Persist derived autonomy knowledge through its designated paths: inventory snapshots, episodes, world facts, and curiosity frontier entries.
