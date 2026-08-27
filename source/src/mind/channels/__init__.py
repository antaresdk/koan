"""
Channels package — M1 Koan Messenger.

Unified multichannel messenger layer on top of EntityManager.
Each channel (Koan self, Email, Telegram, RSS, etc.) is represented
as a `channel` entity with messages stored as `channel_message` entities.

Runtime adapters (subclasses of BaseChannelAdapter) are registered in
ChannelRegistry and can deliver/fetch messages for their channel type.

This package is additive — it does NOT replace existing chat_store.py,
agent_service.py, or channel_adapter.py. KoanSelfChannel (added in M1.4)
is a thin wrapper around the existing chat agent loop.
"""
from .store import ChannelStore, CHANNEL_TYPE, CHANNEL_MESSAGE_TYPE
from .registry import ChannelRegistry
from .koan_self import KoanSelfChannel, KOAN_SELF_KEY
from .protocol import (
    ChannelAdapterProtocol,
    ChannelAdapterMixin,
    Capabilities,
    SubChannel,
    AuthState,
    FetchedEvents,
    ExecuteResult,
)
from .email_adapter import (
    EmailAdapter,
    EmailServerConfig,
    PROVIDER_PRESETS,
    resolve_server,
    parse_email_bytes,
    classify_imap_folder,
    discover_and_persist_email_folders,
    FOLDER_ROLES,
)
from .max_monitor_adapter import MaxMonitorAdapter
from .telegram_monitor_adapter import TelegramMonitorAdapter
from .generic_web_recipe_adapter import GenericWebRecipeAdapter

__all__ = [
    "ChannelStore",
    "ChannelRegistry",
    "KoanSelfChannel",
    "CHANNEL_TYPE",
    "CHANNEL_MESSAGE_TYPE",
    "KOAN_SELF_KEY",
    "ChannelAdapterProtocol",
    "ChannelAdapterMixin",
    "Capabilities",
    "SubChannel",
    "AuthState",
    "FetchedEvents",
    "ExecuteResult",
    "EmailAdapter",
    "EmailServerConfig",
    "PROVIDER_PRESETS",
    "resolve_server",
    "parse_email_bytes",
    "classify_imap_folder",
    "discover_and_persist_email_folders",
    "FOLDER_ROLES",
    "MaxMonitorAdapter",
    "TelegramMonitorAdapter",
    "GenericWebRecipeAdapter",
]
