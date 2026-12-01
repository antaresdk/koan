"""
EmailAdapter — M1.5 MVP.

A :class:`ChannelAdapterProtocol` implementation over IMAP (inbound) and
SMTP (outbound) using the Python stdlib. Credentials are resolved via
``credentials.CredentialVault``; preset servers cover the common Russian
and Western providers. Adapters are intentionally lightweight and
side-effect-free on construction — the IMAP/SMTP connections are opened
lazily per operation.

Design:

* ``imap_factory`` / ``smtp_factory`` are callables returning a connected
  client. Defaults use ``imaplib.IMAP4_SSL`` / ``smtplib.SMTP_SSL``. In
  tests these are replaced with fakes to keep the code deterministic.
* ``fetch_events`` drives on UID monotonic ordering: the cursor is the
  highest UID seen so far. IMAP UIDs in a folder are strictly increasing
  (RFC 3501 §2.3.1.1), so we don't need timestamps.
* ``execute`` supports ``send`` / ``mark_read`` / ``mark_unread`` /
  ``delete`` / ``archive``. Attachment support is present but minimal
  (list of ``{filename, content, mime}`` dicts).
"""
from __future__ import annotations

import email
import email.utils
import imaplib
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any, Callable, Dict, List, Optional

from .protocol import (
    AuthState,
    Capabilities,
    ChannelAdapterMixin,
    ExecuteResult,
    FetchedEvents,
    SubChannel,
)


# ═══════════════════════════════════════�
#  Provider presets
# ═══════════════════════════════════════�

@dataclass(slots=True, frozen=True)
class EmailServerConfig:
    """IMAP + SMTP endpoints for an email provider."""

    imap_host: str
    imap_port: int = 993
    smtp_host: str = ""
    smtp_port: int = 465
    use_ssl: bool = True

    def with_smtp_default(self) -> "EmailServerConfig":
        """Return config with sensible SMTP fallback if missing."""
        if self.smtp_host:
            return self
        return EmailServerConfig(
            imap_host=self.imap_host,
            imap_port=self.imap_port,
            smtp_host=self.imap_host.replace("imap.", "smtp."),
            smtp_port=self.smtp_port,
            use_ssl=self.use_ssl,
        )


#: Preset server configs for common providers. Lowercase domain → config.
PROVIDER_PRESETS: Dict[str, EmailServerConfig] = {
    "gmail.com":    EmailServerConfig("imap.gmail.com",    993, "smtp.gmail.com",    465),
    "mail.ru":      EmailServerConfig("imap.mail.ru",      993, "smtp.mail.ru",      465),
    "list.ru":      EmailServerConfig("imap.mail.ru",      993, "smtp.mail.ru",      465),
    "bk.ru":        EmailServerConfig("imap.mail.ru",      993, "smtp.mail.ru",      465),
    "inbox.ru":     EmailServerConfig("imap.mail.ru",      993, "smtp.mail.ru",      465),
    "yandex.ru":    EmailServerConfig("imap.yandex.ru",    993, "smtp.yandex.ru",    465),
    "yandex.com":   EmailServerConfig("imap.yandex.com",   993, "smtp.yandex.com",   465),
    "ya.ru":        EmailServerConfig("imap.yandex.ru",    993, "smtp.yandex.ru",    465),
    "outlook.com":  EmailServerConfig("outlook.office365.com", 993, "smtp.office365.com", 587, use_ssl=False),
    "hotmail.com":  EmailServerConfig("outlook.office365.com", 993, "smtp.office365.com", 587, use_ssl=False),
}


def resolve_server(email_addr: str, override: Optional[EmailServerConfig] = None) -> Optional[EmailServerConfig]:
    """Return server config for an email address, or ``None`` if unknown."""
    if override is not None:
        return override.with_smtp_default()
    if "@" not in email_addr:
        return None
    domain = email_addr.rsplit("@", 1)[1].lower().strip()
    preset = PROVIDER_PRESETS.get(domain)
    return preset.with_smtp_default() if preset else None


# ═══════════════════════════════════════�
#  Factories (injectable for tests)
# ═══════════════════════════════════════�

def default_imap_factory(cfg: EmailServerConfig):
    """Open an IMAP connection per ``cfg``."""
    if cfg.use_ssl:
        return imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_port, ssl_context=ssl.create_default_context())
    return imaplib.IMAP4(cfg.imap_host, cfg.imap_port)


def default_smtp_factory(cfg: EmailServerConfig):
    """Open an SMTP connection per ``cfg``."""
    if cfg.use_ssl:
        return smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, context=ssl.create_default_context())
    smtp = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port)
    smtp.starttls(context=ssl.create_default_context())
    return smtp


# ═══════════════════════════════════════�
#  Parsing helpers
# ═══════════════════════════════════════�

def _decode_header(value: str) -> str:
    """Decode MIME-encoded header value to a unicode string."""
    if not value:
        return ""
    parts = email.header.decode_header(value)
    out: List[str] = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            try:
                out.append(chunk.decode(enc or "utf-8", errors="replace"))
            except (LookupError, UnicodeDecodeError):
                out.append(chunk.decode("utf-8", errors="replace"))
        else:
            out.append(chunk)
    return "".join(out)


def _payload_as_bytes(payload: object) -> bytes:
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, bytearray):
        return bytes(payload)
    if isinstance(payload, str):
        return payload.encode("utf-8", errors="replace")
    return b""


def _extract_body(msg: email.message.Message) -> str:
    """Extract text/plain body, fallback to text/html stripped."""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition", "")).lower()
            if ctype == "text/plain" and "attachment" not in disp:
                payload = _payload_as_bytes(part.get_payload(decode=True))
                charset = part.get_content_charset() or "utf-8"
                try:
                    return payload.decode(charset, errors="replace")
                except (LookupError, UnicodeDecodeError):
                    return payload.decode("utf-8", errors="replace")
        return ""
    payload = _payload_as_bytes(msg.get_payload(decode=True))
    charset = msg.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, UnicodeDecodeError):
        return payload.decode("utf-8", errors="replace")


def parse_email_bytes(uid: str, raw: bytes) -> Dict[str, Any]:
    """Parse raw RFC822 bytes into a normalized event dict."""
    msg = email.message_from_bytes(raw)
    from_name, from_addr = parseaddr(msg.get("From", ""))
    subject = _decode_header(msg.get("Subject", ""))
    body = _extract_body(msg)
    date_raw = msg.get("Date", "")
    ts = 0.0
    parsed = email.utils.parsedate_to_datetime(date_raw) if date_raw else None
    if parsed is not None:
        ts = parsed.timestamp()
    return {
        "uid": str(uid),
        "message_id": msg.get("Message-ID", ""),
        "from": from_addr,
        "from_name": _decode_header(from_name),
        "to": msg.get("To", ""),
        "subject": subject,
        "body": body,
        "date": date_raw,
        "timestamp": ts,
        "headers": {"Reply-To": msg.get("Reply-To", "")},
    }


# ═══════════════════════════════════════�
#  Adapter
# ═══════════════════════════════════════�

class EmailAdapter(ChannelAdapterMixin):
    """Email channel adapter (IMAP + SMTP).

    Usage::

        adapter = EmailAdapter(
            account="user@mail.ru",
            credential_vault=koan.credentials,  # CredentialVault
        )
        adapter.authenticate({})  # credentials read from vault
        folders = adapter.list_sub_channels()
        events = adapter.fetch_events(limit=20)
        adapter.execute("send", {"to": "x@y", "subject": "hi", "body": "…"})
    """

    channel_type = "email"

    def __init__(
        self,
        account: str,
        credential_vault: Any = None,
        *,
        server: Optional[EmailServerConfig] = None,
        imap_factory: Callable[[EmailServerConfig], Any] = default_imap_factory,
        smtp_factory: Callable[[EmailServerConfig], Any] = default_smtp_factory,
        default_folder: str = "INBOX",
    ) -> None:
        self.account = account.strip().lower()
        self._vault = credential_vault
        self._server = resolve_server(self.account, server)
        self._graph_preset = server is None
        self._imap_factory = imap_factory
        self._smtp_factory = smtp_factory
        self.default_folder = default_folder
        self._password: str = ""
        self._login_username: str = ""
        self._authenticated: bool = False

    # ─── channel metadata ─────────────────────

    def graph_service_id(self) -> Optional[str]:
        """Public preset endpoint only; custom configurations have no graph identity."""
        from channel_graph_source import SERVICES
        preset = resolve_server(self.account)
        if self._graph_preset and preset is not None and self._server == preset and preset.imap_host in SERVICES:
            return preset.imap_host
        return None

    @property
    def channel_key(self) -> str:
        return f"email:{self.account}"

    def describe_capabilities(self) -> Capabilities:
        return Capabilities(
            can_fetch=True,
            can_send=True,
            can_list_sub_channels=True,
            needs_auth=True,
            attachments=True,
            threads=True,
            read_markers=True,
            extra={
                "account": self.account,
                "provider": (self._server.imap_host if self._server else ""),
                "transport": "imap+smtp",
            },
        )

    # ─── auth ─────────────────────────────────

    def _resolve_credentials(self, explicit: Dict[str, Any]) -> Dict[str, Any]:
        """Merge explicitly passed creds with vault lookup.

        Lookup order:
        1. Exact match by email address (e.g. "<address@mail.ru>")
        2. Domain-based match (e.g. "mail.ru") — covers the common case
           where credentials are stored by provider domain rather than
           by full email address.
        """
        creds: Dict[str, Any] = {}
        has_password = False
        if self._vault is not None and hasattr(self._vault, "get"):
            try:
                got = self._vault.get(self.account)
                if got.get("success"):
                    creds["username"] = got.get("username") or self.account
                    has_password = bool(got.get("has_password"))
                    if has_password and hasattr(self._vault, "resolve_ref"):
                        creds["password"] = self._vault.resolve_ref(self.account)
                    else:
                        creds["password"] = got.get("password", "")
            except Exception:  # noqa: BLE001 — vault is best-effort
                pass
            # Fallback: domain-based lookup (e.g. look for "mail.ru").
            # Условие — has_password из get() (T-1092), а не "not password":
            # get() больше не отдаёт значение, и "not password" было бы
            # истинно ВСЕГДА, уводя точное совпадение в чужой домен.
            if not has_password and not creds.get("password") and "@" in self.account:
                domain = self.account.split("@", 1)[1]
                try:
                    got = self._vault.get(domain)
                    if got.get("success"):
                        creds["username"] = got.get("username") or self.account
                        if got.get("has_password") and hasattr(self._vault, "resolve_ref"):
                            creds["password"] = self._vault.resolve_ref(domain)
                        else:
                            creds["password"] = got.get("password", "")
                except Exception:  # noqa: BLE001
                    pass
        if explicit:
            creds.update({k: v for k, v in explicit.items() if v})
        creds.setdefault("username", self.account)
        return creds

    def authenticate(self, credentials: Dict[str, Any]) -> AuthState:
        if self._server is None:
            return AuthState(authenticated=False, reason=f"no preset for {self.account}")
        creds = self._resolve_credentials(credentials or {})
        password = creds.get("password") or ""
        if not password:
            return AuthState(authenticated=False, reason="password not provided")
        try:
            imap = self._imap_factory(self._server)
            imap.login(creds["username"], password)
            imap.logout()
        except Exception as e:  # noqa: BLE001
            return AuthState(authenticated=False, reason=f"IMAP login failed: {e}")
        self._password = password
        self._login_username = creds["username"]
        self._authenticated = True
        return AuthState(
            authenticated=True,
            reason="ok",
            metadata={"account": self.account},
        )

    def refresh_auth(self) -> AuthState:
        if self._authenticated and self._password:
            return AuthState(authenticated=True, reason="cached")
        return self.authenticate({})

    # ─── folders ──────────────────────────────

    def list_sub_channels(self) -> List[SubChannel]:
        if not self._authenticated or self._server is None:
            return []
        try:
            imap = self._imap_factory(self._server)
            imap.login(self._login_username or self.account, self._password)
            typ, data = imap.list()
            out: List[SubChannel] = []
            if typ == "OK" and data:
                for raw in data:
                    line = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                    name, flags = _parse_imap_list_line(line)
                    if not name:
                        continue
                    role = classify_imap_folder(name, flags)
                    out.append(SubChannel(
                        key=name,
                        title=name,
                        icon="folder",
                        metadata={"raw": line, "role": role, "flags": flags},
                    ))
            imap.logout()
            return out
        except Exception:  # noqa: BLE001
            return []

    def discover_folders(self) -> List[Dict[str, Any]]:
        """Enumerate IMAP folders with classified roles.

        Returns:
            List of dicts ``{name, role, flags, programmatic_access}``.
            Empty list on auth/connection failure. ``role`` is one of
            :data:`FOLDER_ROLES`. ``programmatic_access`` is always
            ``"imap"`` for this adapter — kept as an explicit field so
            callers persisting subchannels can record provenance.
        """
        if not self._authenticated or self._server is None:
            return []
        try:
            imap = self._imap_factory(self._server)
            imap.login(self._login_username or self.account, self._password)
            typ, data = imap.list()
        except Exception:  # noqa: BLE001
            return []

        out: List[Dict[str, Any]] = []
        if typ == "OK" and data:
            for raw in data:
                line = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
                name, flags = _parse_imap_list_line(line)
                if not name:
                    continue
                role = classify_imap_folder(name, flags)
                out.append({
                    "name": name,
                    "role": role,
                    "flags": flags,
                    "programmatic_access": "imap",
                })
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
        return out

    # ─── fetch ────────────────────────────────

    def fetch_events(
        self, *, cursor: str = "", limit: int = 50,
    ) -> FetchedEvents:
        if not self._authenticated or self._server is None:
            return FetchedEvents()
        folder = self.default_folder
        try:
            imap = self._imap_factory(self._server)
            imap.login(self._login_username or self.account, self._password)
            typ, _ = imap.select(folder, readonly=True)
            if typ != "OK":
                imap.logout()
                return FetchedEvents()

            # Search UIDs: if cursor present, fetch everything with uid > cursor.
            query = f"UID {int(cursor) + 1}:*" if cursor and cursor.isdigit() else "ALL"
            typ, data = imap.uid("SEARCH", None, query)
            if typ != "OK" or not data or not data[0]:
                imap.logout()
                return FetchedEvents(next_cursor=cursor)

            uids = data[0].split()
            # UIDs come ascending; we want most-recent first and cap by limit.
            uids_recent = uids[-limit:]
            events: List[Dict[str, Any]] = []
            max_uid = int(cursor) if cursor and cursor.isdigit() else 0
            for uid in uids_recent:
                uid_s = uid.decode() if isinstance(uid, (bytes, bytearray)) else str(uid)
                typ, msg_data = imap.uid("FETCH", uid_s, "(RFC822)")
                if typ != "OK" or not msg_data:
                    continue
                raw = _extract_rfc822(msg_data)
                if raw is None:
                    continue
                parsed = parse_email_bytes(uid_s, raw)
                parsed["folder"] = folder
                events.append(parsed)
                try:
                    max_uid = max(max_uid, int(uid_s))
                except ValueError:
                    pass
            imap.logout()
            events.sort(key=lambda e: e.get("timestamp", 0), reverse=True)
            has_more = len(uids) > len(uids_recent)
            return FetchedEvents(
                events=events,
                next_cursor=str(max_uid) if max_uid else cursor,
                has_more=has_more,
            )
        except Exception:  # noqa: BLE001
            return FetchedEvents(next_cursor=cursor)

    # ─── execute ──────────────────────────────

    def execute(
        self, command: str, args: Optional[Dict[str, Any]] = None,
    ) -> ExecuteResult:
        args = args or {}
        if not self._authenticated or self._server is None:
            return ExecuteResult(success=False, error="not authenticated")

        if command == "send":
            return self._cmd_send(args)
        if command == "mark_read":
            return self._cmd_store_flag(args, r"+FLAGS", r"\Seen")
        if command == "mark_unread":
            return self._cmd_store_flag(args, r"-FLAGS", r"\Seen")
        if command == "delete":
            return self._cmd_delete(args)
        if command == "archive":
            return self._cmd_move(args, args.get("target", "Archive"))
        return ExecuteResult(success=False, error=f"unsupported command: {command}")

    # internals
    def _cmd_send(self, args: Dict[str, Any]) -> ExecuteResult:
        to_addr = (args.get("to") or "").strip()
        subject = args.get("subject", "")
        body = args.get("body", "")
        if not to_addr:
            return ExecuteResult(success=False, error="'to' required")
        server = self._server
        if server is None:
            return ExecuteResult(success=False, error="server not configured")
        msg = EmailMessage()
        msg["From"] = self.account
        msg["To"] = to_addr
        msg["Subject"] = subject
        if args.get("in_reply_to"):
            msg["In-Reply-To"] = args["in_reply_to"]
            msg["References"] = args["in_reply_to"]
        msg.set_content(body or "")
        for att in args.get("attachments") or []:
            content = att.get("content", b"")
            if isinstance(content, str):
                content = content.encode("utf-8")
            maintype, _, subtype = (att.get("mime") or "application/octet-stream").partition("/")
            msg.add_attachment(
                content,
                maintype=maintype or "application",
                subtype=subtype or "octet-stream",
                filename=att.get("filename", "attachment.bin"),
            )
        try:
            smtp = self._smtp_factory(server)
            smtp.login(self._login_username or self.account, self._password)
            smtp.send_message(msg)
            smtp.quit()
        except Exception as e:  # noqa: BLE001
            return ExecuteResult(success=False, error=f"SMTP error: {e}")
        return ExecuteResult(success=True, result={"to": to_addr, "subject": subject})

    def _cmd_store_flag(self, args: Dict[str, Any], op: str, flag: str) -> ExecuteResult:
        uid = str(args.get("uid") or "").strip()
        if not uid:
            return ExecuteResult(success=False, error="'uid' required")
        folder = args.get("folder") or self.default_folder
        server = self._server
        if server is None:
            return ExecuteResult(success=False, error="server not configured")
        try:
            imap = self._imap_factory(server)
            imap.login(self._login_username or self.account, self._password)
            imap.select(folder)
            typ, _ = imap.uid("STORE", uid, op, flag)
            imap.logout()
        except Exception as e:  # noqa: BLE001
            return ExecuteResult(success=False, error=f"IMAP error: {e}")
        return ExecuteResult(success=typ == "OK", result={"uid": uid, "flag": flag})

    def _cmd_delete(self, args: Dict[str, Any]) -> ExecuteResult:
        uid = str(args.get("uid") or "").strip()
        if not uid:
            return ExecuteResult(success=False, error="'uid' required")
        folder = args.get("folder") or self.default_folder
        server = self._server
        if server is None:
            return ExecuteResult(success=False, error="server not configured")
        try:
            imap = self._imap_factory(server)
            imap.login(self._login_username or self.account, self._password)
            imap.select(folder)
            imap.uid("STORE", uid, r"+FLAGS", r"\Deleted")
            imap.expunge()
            imap.logout()
        except Exception as e:  # noqa: BLE001
            return ExecuteResult(success=False, error=f"IMAP error: {e}")
        return ExecuteResult(success=True, result={"uid": uid, "deleted": True})

    def _cmd_move(self, args: Dict[str, Any], target: str) -> ExecuteResult:
        uid = str(args.get("uid") or "").strip()
        if not uid:
            return ExecuteResult(success=False, error="'uid' required")
        folder = args.get("folder") or self.default_folder
        server = self._server
        if server is None:
            return ExecuteResult(success=False, error="server not configured")
        try:
            imap = self._imap_factory(server)
            imap.login(self._login_username or self.account, self._password)
            imap.select(folder)
            # UID MOVE is RFC 6851; fall back to COPY+DELETE if unsupported.
            try:
                typ, _ = imap.uid("MOVE", uid, target)
            except (imaplib.IMAP4.error, AttributeError):
                typ = "NO"
            if typ != "OK":
                imap.uid("COPY", uid, target)
                imap.uid("STORE", uid, r"+FLAGS", r"\Deleted")
                imap.expunge()
            imap.logout()
        except Exception as e:  # noqa: BLE001
            return ExecuteResult(success=False, error=f"IMAP error: {e}")
        return ExecuteResult(success=True, result={"uid": uid, "target": target})


# ═══════════════════════════════════════�
#  Low-level helpers
# ═══════════════════════════════════════�

#: Roles produced by :func:`classify_imap_folder`.
FOLDER_ROLES = (
    "inbox", "sent", "drafts", "trash", "spam", "archive",
    "social", "promo", "notifications", "forums", "important",
    "starred", "all_mail", "custom",
)


# Special-use flags per RFC 6154 → role. Lowercase for case-insensitive match.
_SPECIAL_USE_TO_ROLE: Dict[str, str] = {
    "\\inbox":     "inbox",
    "\\sent":      "sent",
    "\\drafts":    "drafts",
    "\\trash":     "trash",
    "\\junk":      "spam",
    "\\archive":   "archive",
    "\\all":       "all_mail",
    "\\important": "important",
    "\\flagged":   "starred",
}


# Name-based heuristic patterns. First match wins. Russian + English + Gmail.
# Matched case-insensitively against the basename (last segment of the path).
_NAME_PATTERNS: List[tuple[str, str]] = [
    ("inbox",         "inbox"),
    ("входящие",      "inbox"),
    ("входящ",        "inbox"),
    ("sent mail",     "sent"),
    ("sent items",    "sent"),
    ("sent",          "sent"),
    ("отправленные",  "sent"),
    ("отправлен",     "sent"),
    ("drafts",        "drafts"),
    ("черновик",      "drafts"),
    ("trash",         "trash"),
    ("корзина",       "trash"),
    ("bin",           "trash"),
    ("deleted",       "trash"),
    ("удаленн",       "trash"),
    ("spam",          "spam"),
    ("junk",          "spam"),
    ("спам",          "spam"),
    ("archive",       "archive"),
    ("all mail",      "all_mail"),
    ("архив",         "archive"),
    ("вся почта",     "all_mail"),
    ("social",        "social"),
    ("социальные",    "social"),
    ("forums",        "forums"),
    ("форумы",        "forums"),
    ("promo",         "promo"),
    ("promotions",    "promo"),
    ("промоакции",    "promo"),
    ("промо",         "promo"),
    ("updates",       "notifications"),
    ("notifications", "notifications"),
    ("уведомления",   "notifications"),
    ("рассылки",      "notifications"),
    ("important",     "important"),
    ("важное",        "important"),
    ("starred",       "starred"),
    ("отмеченные",    "starred"),
    ("flagged",       "starred"),
]


def classify_imap_folder(
    name: str,
    special_use_flags: Optional[List[str]] = None,
) -> str:
    """Classify an IMAP folder by RFC 6154 special-use flag and/or name.

    Args:
        name: full folder path (e.g. "INBOX", "[Gmail]/Sent Mail",
            "Входящие/Подписки").
        special_use_flags: optional list of RFC 6154 flags from the IMAP
            LIST response (e.g. ``["\\Sent", "\\HasNoChildren"]``). Flags
            beat name heuristics — they are server-declared semantics.

    Returns:
        One of :data:`FOLDER_ROLES`. Falls back to ``"custom"`` when no
        signal matches.
    """
    if special_use_flags:
        for flag in special_use_flags:
            role = _SPECIAL_USE_TO_ROLE.get(str(flag).lower().strip())
            if role:
                return role

    if not name:
        return "custom"

    # Use the basename for matching: "[Gmail]/Sent Mail" → "Sent Mail".
    basename = name.rsplit("/", 1)[-1].strip().lower()
    if basename == "inbox":
        return "inbox"

    for needle, role in _NAME_PATTERNS:
        if needle in basename:
            return role

    return "custom"


def _parse_imap_list_line(line: str) -> tuple[str, List[str]]:
    """Parse an IMAP LIST response line into ``(folder_name, flags)``.

    Format per RFC 3501 §7.2.2::

        '(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"'

    Args:
        line: raw response line as a string.

    Returns:
        Tuple of (folder_name, flags). Returns ``("", [])`` on parse
        failure or empty input. The folder name has surrounding quotes
        stripped. Flags are returned with their leading backslash so
        callers can match against ``\\Sent`` etc. directly.
    """
    if not line:
        return "", []

    # Flags block: between first "(" and matching ")".
    flags: List[str] = []
    if line.startswith("("):
        end = line.find(")")
        if end > 0:
            flags_block = line[1:end].strip()
            flags = [f for f in flags_block.split() if f]
            line = line[end + 1:].strip()

    # Folder name: the last quoted string on the line. Handles names with
    # spaces (e.g. "[Gmail]/Sent Mail") which would break a naive rsplit.
    name = ""
    if line.endswith('"'):
        # Find the matching opening quote (search backwards).
        last = len(line) - 1
        prev = line.rfind('"', 0, last)
        if prev >= 0:
            name = line[prev + 1:last]
    if not name:
        # Fallback: last whitespace-separated token, with optional quotes.
        parts = line.rsplit(" ", 1)
        if parts:
            tok = parts[-1].strip()
            if tok.startswith('"') and tok.endswith('"'):
                tok = tok[1:-1]
            name = tok
    return name, flags


def _parse_folder_name(line: str) -> str:
    """Extract folder name from an IMAP LIST response line.

    Thin compatibility wrapper around :func:`_parse_imap_list_line`. Kept
    for backwards compatibility with the existing
    :meth:`EmailAdapter.list_sub_channels` path.

    Examples::
        '(\\HasNoChildren) "/" "INBOX"'  → 'INBOX'
        '(\\HasChildren) "/" "[Gmail]"'  → '[Gmail]'
    """
    name, _ = _parse_imap_list_line(line)
    return name


def _extract_rfc822(msg_data: Any) -> Optional[bytes]:
    """Pull the RFC822 body out of an imap.uid('FETCH', …) response."""
    if not msg_data:
        return None
    for part in msg_data:
        if isinstance(part, tuple) and len(part) >= 2:
            payload = part[1]
            if isinstance(payload, (bytes, bytearray)):
                return bytes(payload)
    return None


# ═══════════════════════════════════════�
#  Folder discovery + ChannelStore integration
# ═══════════════════════════════════════�

#: Sort weight per role — controls sidebar ordering when persisted as
#: subchannels. Inbox first, custom last.
_ROLE_SORT_WEIGHT: Dict[str, int] = {
    "inbox": 100, "important": 90, "starred": 85, "sent": 80,
    "drafts": 70, "archive": 60, "all_mail": 55, "social": 50,
    "forums": 45, "promo": 40, "notifications": 35,
    "spam": 20, "trash": 10, "custom": 0,
}


def discover_and_persist_email_folders(
    *,
    adapter: "EmailAdapter",
    channel_store: Any,
    parent_channel_key: str = "",
) -> Dict[str, Any]:
    """Discover IMAP folders for an authenticated EmailAdapter and persist
    them as subchannels under the email account's root channel.

    The caller is responsible for calling :meth:`EmailAdapter.authenticate`
    beforehand. Folders are classified by RFC 6154 special-use flags then
    by name heuristics (Russian + English + Gmail) — see
    :func:`classify_imap_folder`.

    Args:
        adapter: authenticated EmailAdapter instance.
        channel_store: ``ChannelStore`` instance providing
            ``register_subchannel(parent_channel_key, channel_key, title,
            kind, metadata, sort_weight, capabilities)``.
        parent_channel_key: optional override; defaults to the adapter's
            ``channel_key`` (``email:<account>``).

    Returns:
        ``{"success": bool, "discovered": int, "registered": int,
        "skipped": int, "by_role": {role: count}, "folders": [...]}``.
        On failure: ``{"success": False, "error": str}``.
    """
    if not getattr(adapter, "_authenticated", False):
        return {"success": False, "error": "adapter not authenticated"}

    folders = adapter.discover_folders()
    if not folders:
        return {
            "success": True,
            "discovered": 0,
            "registered": 0,
            "skipped": 0,
            "by_role": {},
            "folders": [],
        }

    parent_key = parent_channel_key or adapter.channel_key
    by_role: Dict[str, int] = {}
    registered = 0
    skipped = 0
    out_folders: List[Dict[str, Any]] = []
    for folder in folders:
        name = folder["name"]
        role = folder["role"]
        by_role[role] = by_role.get(role, 0) + 1
        sub_key = f"{parent_key}/{name}"
        try:
            res = channel_store.register_subchannel(
                parent_channel_key=parent_key,
                channel_key=sub_key,
                title=name,
                kind=role,
                sort_weight=_ROLE_SORT_WEIGHT.get(role, 0),
                metadata={
                    "imap_name": name,
                    "imap_flags": folder["flags"],
                    "programmatic_access": folder["programmatic_access"],
                    "role": role,
                },
                capabilities={
                    "can_fetch": True,
                    "can_send": role in ("inbox", "drafts", "sent"),
                },
            )
            if res.get("success"):
                registered += 1
            else:
                skipped += 1
        except Exception:  # noqa: BLE001 — best effort per folder
            skipped += 1
        out_folders.append({
            "name": name,
            "role": role,
            "channel_key": sub_key,
        })

    return {
        "success": True,
        "discovered": len(folders),
        "registered": registered,
        "skipped": skipped,
        "by_role": by_role,
        "folders": out_folders,
    }
