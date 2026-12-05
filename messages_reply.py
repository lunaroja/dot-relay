"""Bound reply lookups to the enrolled conversation and the sent message."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

MAX_REPLY_SECONDS = 90
MESSAGE_LIMIT = 8


class TurnDenied(ValueError):
    """A request or message does not match the enrolled voice turn."""


class ReplyLookupError(RuntimeError):
    """The reader rejected a bounded query."""


@dataclass(frozen=True)
class DotConversation:
    chat_id: str
    sender_id: str

    def __post_init__(self):
        if not self.chat_id or not self.sender_id or self.sender_id in {"me", "unknown"}:
            raise ValueError("The Dot conversation and sender must be pinned")

    def query(self, *, start: datetime, end: datetime) -> dict:
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("Use offset-aware timestamps")
        if not timedelta(0) < end - start <= timedelta(seconds=MAX_REPLY_SECONDS):
            raise ValueError("Invalid reply window")
        return {
            "chatId": self.chat_id,
            "participants": [self.sender_id],
            "start": start.astimezone(timezone.utc).isoformat(),
            "end": end.astimezone(timezone.utc).isoformat(),
            "limit": MESSAGE_LIMIT,
            "attachments": False,
        }

    def outgoing_ids(self, messages, *, text, start, end) -> set[str]:
        """Return exact outgoing matches, rejecting incomplete or invalid readback."""
        if len(messages) >= MESSAGE_LIMIT:
            raise TurnDenied("Outgoing message lookup reached its result limit")
        identities = set()
        for message in messages:
            if not self._in_conversation(message, "me") or message.get("text") != text:
                continue
            received = self._message_time(message)
            if received is None:
                raise TurnDenied("Outgoing message has no usable timestamp")
            if not start <= received < end:
                continue
            identity = message.get("@id")
            try:
                if str(UUID(identity)) != identity.lower():
                    raise ValueError
            except (AttributeError, TypeError, ValueError):
                raise TurnDenied("Outgoing message has no usable ID") from None
            identities.add(identity)
        return identities

    def _in_conversation(self, message, expected_sender):
        if not isinstance(message, dict):
            return False
        sender, chat = message.get("sender"), message.get("isPartOf")
        return (isinstance(sender, dict) and sender.get("@id") == expected_sender
                and isinstance(chat, dict) and chat.get("@id") == self.chat_id)

    @staticmethod
    def _message_time(message):
        try:
            date = datetime.fromisoformat(message.get("createdAt", ""))
        except (TypeError, ValueError):
            return None
        return date if date.tzinfo is not None else None

    def matching_parts(self, messages, *, thread_root, start, end) -> list[tuple[str, str, bool]]:
        """Return native reply parts in timestamp order, each tied to the same root."""
        if len(messages) > MESSAGE_LIMIT:
            raise TurnDenied("Unexpected message result count")
        parts = {}
        # iMCP preserves Madrid's newest-first database order. Reverse it before
        # the stable timestamp sort: createdAt loses subsecond precision, while
        # UUIDs carry no chronological information.
        for message in reversed(messages):
            if not self._in_conversation(message, self.sender_id):
                continue
            root = message.get("threadRoot")
            if not isinstance(root, dict) or root.get("@id") != thread_root:
                continue
            received = self._message_time(message)
            if received is None or not start <= received < end:
                continue
            identity = message.get("@id")
            if not isinstance(identity, str) or not identity or len(identity) > 512 or identity == thread_root:
                continue
            reply = message.get("text")
            if not isinstance(reply, str) or len(reply) > 2700:
                continue
            if any(not c.isprintable() and c not in "\r\n\t" for c in reply):
                continue
            reply = reply.strip()
            complete = reply.endswith("∎")
            if complete:
                reply = reply[:-1].strip()
            if len(reply) > 2500:
                continue
            part = (received, " ".join(reply.split()), complete)
            if identity in parts and parts[identity] != part:
                raise TurnDenied("Conflicting Dot message identity")
            parts[identity] = part
        return [(identity, reply, complete) for identity, (_, reply, complete) in
                sorted(parts.items(), key=lambda item: item[1][0])]
