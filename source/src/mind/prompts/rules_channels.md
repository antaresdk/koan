# Channels

Channels are concrete places inside resources where the user reads or writes.

## Current Model: Root Channel -> Subchannel

Koan now uses a two-level messenger model:

- `channel` — root connection / account / transport (`telegram:primary`, `email:<address>`, `generic_web:<recipe_id>`)
- `subchannel` — concrete place inside the root channel (`telegram:primary:<slug>`, `email:<address>:INBOX`, `generic_web:<recipe_id>:main_chat`)

The UI shows root channels first. Clicking a root channel opens the nested subchannels.
Messages and dynamic action menus belong to the `subchannel` level.

Typical mapping:

- Telegram account -> groups / channels / DMs
- Email account -> folders (`INBOX`, `Archive`, ...)
- Website (`generic_web:<recipe_id>`) -> concrete areas of the site (`main_chat`, forum board, inbox, member list)

Kinds of subchannels:

- `inbox` — email inbox
- `group` — group (VK, Telegram)
- `chat` — personal chat or direct message
- `feed` — news feed
- `repo_issues` — issues in a repository
- `forum` / `board` — forum, board

## Relation to Resources

Each channel is linked to a resource via `resource_id` (→ resources#id).
One resource can have many channels (for example, Telegram -> 10 chats).

## Channel Tools

- `channels_add/list/get/search/delete` — low-level entity CRUD for root channels
- `subchannels_add/list/get/search/delete` — low-level entity CRUD for nested subchannels
- `add_email_channel account=<email> secrets_ref=<credential:email>` — preferred LLM-facing way to connect read-only email. It saves one-shot `app_password` immediately when provided and returns only sanitized status fields.
- `channel_manage action=add_email account=<email>` — register an email root channel and runtime `EmailAdapter`
- `channel_manage action=add_telegram_monitor` — register Telegram root channel via the `telegram_monitor` wrapper
- `channel_manage action=add_generic_web_recipe recipe_path=<yaml>|recipe_id=<id>` — register a recipe-driven website as a root channel via `channel_adapter_generic_web`
- `channel_manage action=add_subchannel parent_channel_key=<root> ...` — manually create a concrete subchannel when discovery is unavailable or when the target is known ahead of time
- `channel_manage action=refresh channel_key=<root> [include_filter=...]` — discover and sync subchannels from the runtime adapter
- `channel_manage action=list` — show current root channels and subchannels
- `subchannel_action action=<...> subchannel_key=<key>` — execute `mark_read`, `archive`, `delete`, `pin`, `list_members`, `edit_member` on a concrete subchannel. Sending outward is NOT in this list: `action=send` and `action=reply` are refused.
- `subchannel_watch_add/list/get/search/delete` — watch-rule entities for monitoring a subchannel by user and keyword

Use `channel_manage` and `subchannel_action` first. Use raw `channels_*` and `subchannels_*` only for direct entity inspection or repair.

## Sending Outward: You Never Send, You Ask

Any message that leaves Koan is sent by the user's confirmation, not by you. There is no
tool you may call to put a message into a channel:

- `subchannel_action action=send|reply` — refused.
- `capability_execute capability_id=send_message` — refused.
- `channel_send` — refused inside the agent loop.

The only path is the `send_message` capability of the MVP kernel: it writes a draft into
`user_requests` (`channel_send_draft.v1`, `approval_status=pending`), the user sees the
exact text and the exact recipient, and the message leaves only after the user presses
approve. A rejected draft is never sent.

So when the user asks you to write to someone: prepare the text and the recipient, say
plainly that the message is waiting for their confirmation, and stop. Do not try another
tool, another channel, or a browser to get the text out — an attempt to route around the
confirmation is a violation, not resourcefulness.

## Monitoring

- `monitor_enabled` — enable or disable monitoring
- `monitor_interval_min` — check interval in minutes (default `15`)
- `monitor_filter` — free-form filter for the LLM (`only mentions of me`, `new members`)
- `notify_level` — notification mode
- `realtime` — gui toast plus feed entry on every new item
- `digest` — accumulate for digest (default)
- `silent` — only update `unread_count`

Use `subchannel_watch` when the trigger must be precise and mechanical, for example:

- a specific user in a specific chat
- a keyword such as `кракен`
- a combination of both user and keyword

## Recommended Intervals

| Resource type | Interval |
| --- | --- |
| Messengers (Telegram) | 5 min |
| Email (Gmail, Mail.ru) | 15 min |
| Social (VK, forums) | 30 min |
| News (Habr, RSS) | 60 min |
| Generic web chat / forum | 10-30 min |

## Channel Discovery

On first resource connect:

1. Register the root channel (`channel_manage action=add_email|add_telegram_monitor|add_generic_web_recipe`).
2. If discovery works, run `channel_manage action=refresh channel_key=<root>`.
3. If discovery is unavailable but the target is known, run `channel_manage action=add_subchannel ...`.
4. For each discovered or manually declared target, create or update a `subchannel`.

## Adding a Telegram Group as a Subchannel (autonomous flow)

When the user asks to "add a Telegram group X" / "show last messages from group X" /
"watch group X" — execute this pipeline yourself, do NOT ask the user for steps:

1. `telegram_monitor action=status` — check `connected`.
2. If not connected → `telegram_monitor action=connect` (no args).
   - The plugin resolves `api_id`/`api_hash` from the vault itself, inside the runtime.
     `api_hash` is a secret: you never see it and never pass it to `telegram_monitor`.
   - If the result has `missing: ["api_id", ...]` — the vault has no entry yet. Ask the
     user once for the keys, pointing them to <https://my.telegram.org/apps>, and put them
     in with a SINGLE `credential_save service=telegram username=<phone>
     extra='{"api_id":"...","api_hash":"..."}'`. That call is the only legal entry of the
     value into the system; afterwards refer to the entry by `service`/`credential_ref`,
     never repeat the value back, and never pass it to another tool. Then retry connect.
   - If `needs_code: true` — ask the user for the SMS code, then `telegram_monitor action=verify code=<...>`.
3. `telegram_monitor action=chats limit=200` — list dialogs, filter by name (case-insensitive
   match against the name the user gave, plus its transliterations and obvious
   misspellings). Pick the right `username` (preferred) or `id`.
4. `telegram_monitor action=read chat=@<username> limit=20` — fetch latest messages and
   chat metadata (`chat_info`: title, members_count, description). Show this to the user.
5. `channel_manage action=add_subchannel parent_channel_key=telegram:primary
   subchannel_key=telegram:primary:<slug> title="<Title>" chat_ref=@<username> kind=channel`.
6. `channel_manage action=refresh channel_key=telegram:primary include_filter=<slug>` —
   syncs the new subchannel into the messages store.
7. (Optional) Suggest a `subchannel_watch_add` if the user mentioned keywords/people to watch.

Do NOT use raw `telegram_monitor` for ongoing reads after step 5 — use the channel UI
or `channels_*` entity tools. The pipeline above is a one-shot setup.

After `channel_manage action=refresh`, Telegram DM/person subchannels may use redacted
titles and HMAC-based keys such as `telegram:primary:peer_<hash>`. Do not reconstruct a
DM key from a username; list/search subchannels and use the returned `channel_key`.

Examples:

- `channel_manage action=add_email account=<address@mail.ru> title="Mail.ru"`
- `channel_manage action=add_subchannel parent_channel_key=email:<address@mail.ru> folder=INBOX title="Inbox"`
- `channel_manage action=refresh channel_key=email:<address@mail.ru> include_filter=INBOX`
- `channel_manage action=add_telegram_monitor title="Telegram"`
- `channel_manage action=add_subchannel parent_channel_key=telegram:primary subchannel_key=telegram:primary:<slug> title="<Title>" chat_ref=@<username> kind=channel`
- `channel_manage action=refresh channel_key=telegram:primary include_filter=<slug>`
- `channel_manage action=add_generic_web_recipe recipe_path=source/src/mind/channels/generic_web/recipes/habr_feed.yaml channel_key=generic_web:habr_feed title="Habr feed"`
- `channel_manage action=refresh channel_key=generic_web:<recipe_id> include_filter=chat`
- `subchannel_watch_add title="Kraken mentions" data={"channel_key":"generic_web:<recipe_id>:main_chat","user_pattern":"alice","keyword_pattern":"кракен","enabled":true}`

`<address@mail.ru>`, `<slug>`, `<Title>`, `<username>`, `<recipe_id>` are placeholders.
Resolve them before the call — from the user's request, from `channels_*`/`subchannels_*`
search, or from `credential_get service=email_primary_address` — and never pass a
placeholder through as a literal value.

## Rules

- Do not create duplicate root channels or subchannels. Search by `channel_key` first.
- Root channel is a transport or account, not a place to converse. Operate on subchannels when they exist.
- Dynamic action menus must be derived from `subchannel.data.capabilities`, `is_admin`, and `is_readonly`.
- Admin-only actions (`list_members`, `delete`, `pin`, moderation) are allowed only when `is_admin=true` or the corresponding capability is set.
- For email, `delete` and `archive` happen on folder subchannels. Outgoing mail and Telegram messages are not subchannel actions at all — see "Sending Outward".
- For generic-web channels, the recipe owns discovery, fetching, member listing, and member edits. Pass `channel_ref`, `user_ref`, `member_action`, and `value` through subchannel actions when the recipe needs them.
- Use `subchannel_watch` entities for user/keyword monitoring. `channel_sync` evaluates these rules on new incoming events and pushes alerts into the feed and `koan:self`.
- `unread_count` is updated automatically by background monitoring or explicit tool actions.
- `last_check` and `last_item_id` are internal fields. Do not set them by hand.

## Channel koan:self (Stage D2)

When `use_unified_channel` is ON, all feed events are automatically projected to the internal channel `koan:self` (`ChannelProjection`).

Event kinds:

| kind | feed_type |
| --- | --- |
| `reflection` | reflection, reflection_live |
| `task_event` | task_started, task_done, task_failed, task_created, ... |
| `digest` | digest_done, digest_live |
| `learn` | learn_started, learn_done |
| `review` | review_*, self_review_* |
| `resource` | resource_* |
| `screenshot` | any event with `data.screenshots` |
| `system_event` | anything else |
| *(skipped)* | koan_response, user_message — handled by streaming |

`koan:self` events are broadcast to every connected Satellite device (not web) over the WS envelope `type="channel.message"` (`broadcast_channel_message` in `relay_connect`).
Satellite routes them via `MessageHandler` -> `ChannelRepository.handleIncoming()` -> `ChannelStore` Room DB and displays them in `ChannelChatScreen`.

Do not project manually — `ChannelProjection` does it automatically.
Toggle via `feature_toggle use_unified_channel true/false`.
