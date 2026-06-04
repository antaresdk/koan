CHANNEL-ADAPTER PLUGINS (M2.1+) — how to write a messenger-channel adapter.

A plugin becomes a **ChannelAdapter** if it is both a regular tool-plugin AND
exports `CHANNEL_KEY` + a factory. The plugin loader reads the metadata,
instantiates the adapter via the factory, and registers it in `ChannelRegistry` + `ChannelStore`.

──────────────────────────────────────────────
FAST PATH: channel_adapter_create (M2.4)
──────────────────────────────────────────────
If the user says "connect me to service X" / "write an adapter for Y" —
generate the plugin with a single call:

```
channel_adapter_create(
    name="channel_adapter_mastodon",
    channel_key="mastodon:main",
    channel_title="Mastodon (main)",
    channel_type="mastodon",
    channel_category="social",
    channel_icon="elephant",
    description="Read the public Mastodon timeline",
    can_fetch=True, can_send=False,
    fetch_body='...Python without def, must populate events/next_cursor...',
)
```

The tool generates CHANNEL_* constants, the adapter class, the
`create_channel_adapter` factory, stubs for `fetch_events`/`execute`,
writes the file into `build/projects/_plugins/`, verifies compilation,
reloads plugin_loader and registers the adapter in `ChannelRegistry`.
After that, finish `fetch_body`/`send_body` via `plugin_edit` if any TODOs remain.

──────────────────────────────────────────────
MINIMAL TEMPLATE (save as build/projects/_plugins/channel_adapter_rss.py):
──────────────────────────────────────────────
```python
TOOL_NAME = "rss_channel"
TOOL_DESCRIPTION = "RSS/Atom feed reader as a Koan messenger channel"
TOOL_ARGS = {}
TOOL_TAGS = ["rss", "feed", "news", "channel", "adapter"]

# ── Channel-adapter metadata ──
CHANNEL_KEY      = "rss:main"       # unique channel id (prefix:name)
CHANNEL_TITLE    = "RSS Feed"       # human-readable name in UI
CHANNEL_TYPE     = "rss"            # prefix; becomes the default adapter for rss:*
CHANNEL_CATEGORY = "feeds"          # category in ChannelStore (resources/feeds/social/koan)
CHANNEL_ICON     = "antenna"

# ── Factory: ONE of two ──
# Variant A — function:
def create_channel_adapter(koan=None):
    return RSSAdapter(koan=koan)
# Variant B — class (loader instantiates with koan=bridge):
# CHANNEL_ADAPTER = RSSAdapter

# ── run() still required for tool-interface compatibility ──
def run(**kwargs):
    return {"success": True, "result": "rss_channel is a channel adapter"}


class RSSAdapter:
    def __init__(self, koan=None):
        self.koan = koan   # KoanBridge — use it for entity_add/net_http/...

    # ── Required: poll for new events ──
    def fetch_events(self, cursor: str = "", limit: int = 50):
        """Return FetchedEvents (or compatible) with .events / .next_cursor.
        cursor — opaque string we previously returned (channel_sync stored it in ChannelStore).
        """
        from channels.protocol import FetchedEvents
        events = []
        # ... net_http, RSS parsing, etc. ...
        return FetchedEvents(events=events, next_cursor="<latest_id>", has_more=False)

    # ── Recommended: declare capabilities for UI ──
    def describe_capabilities(self):
        from channels.protocol import Capabilities
        return Capabilities(can_fetch=True, can_send=False, needs_auth=False)

    # ── Optional: send outgoing ──
    # def send(self, msg): ...
```

──────────────────────────────────────────────
EVENT DICT FORMAT (inside FetchedEvents.events)
──────────────────────────────────────────────
Arbitrary dicts, but recommended keys (channel_sync understands them):
- `uid` or `id`   — unique event id (goes to `external_id` → auto-dedup)
- `from` / `sender` — sender string
- `subject`         — subject (optional)
- `body` / `text`   — main content
- `folder`          — sub-channel/folder (optional)
Anything else ends up in `metadata.raw` of the channel_message.

──────────────────────────────────────────────
CURSOR (resume state)
──────────────────────────────────────────────
`ChannelStore.get_cursor(channel_key)` / `set_cursor(channel_key, value)` are called by
`channel_sync`. The adapter does not store the cursor itself — it only returns `next_cursor`
in FetchedEvents, and the engine persists it. Cursor survives rebuild/reload.

──────────────────────────────────────────────
HOT-RELOAD
──────────────────────────────────────────────
After `plugin_edit` / `plugin_create` the engine calls `reload_one(name)`:
the old adapter is unregistered from `ChannelRegistry`, the factory creates a new instance,
and the channel cursor is preserved (stored in ChannelStore, not in the adapter).

──────────────────────────────────────────────
CAPABILITIES (channels/protocol.py — Capabilities dataclass)
──────────────────────────────────────────────
- `can_fetch`              — can poll for new events (required True for source channels)
- `can_send`               — can send outgoing messages
- `can_list_sub_channels`  — has nested sub-channels (email folders, matrix rooms)
- `needs_auth`             — requires login/token (UI shows "Connect" button)
- `attachments`            — supports attachments
- `threads`                — supports reply threads
- `read_markers`           — mark-as-read/unread

──────────────────────────────────────────────
DOS / DON'TS
──────────────────────────────────────────────
OK: CHANNEL_KEY is snake_case with prefix: `rss:main`, `telegram:chat123`, `email:inbox`
OK: Factory accepts keyword `koan=None` (optionally uses koan-bridge)
OK: `fetch_events` ALWAYS returns an object (FetchedEvents or dict-compatible); empty → `FetchedEvents()`
OK: External_id (uid/id) is unique and stable — otherwise duplicates pile up
OK: If `CHANNEL_CATEGORY` is omitted — store puts the channel into `resources`

BAD: fetch_events blocking for long (>30s) — polling is shared
BAD: storing state in the adapter that must survive restart — use cursor + ChannelStore
BAD: CHANNEL_KEY without create_channel_adapter/CHANNEL_ADAPTER = plugin works as a regular tool, adapter ignored (warning in logs)
