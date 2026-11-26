"""Bound reply queries and verify the result belongs to the enrolled Dot conversation."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

MAX_REPLY_SECONDS = 90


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

    def query(self, *, receipt: str, sent_at: datetime, closes_at: datetime) -> dict:
        if sent_at.tzinfo is None or closes_at.tzinfo is None:
            raise ValueError("Use offset-aware timestamps")
        if not timedelta(0) < closes_at - sent_at <= timedelta(seconds=MAX_REPLY_SECONDS):
            raise ValueError("Invalid reply window")
        return {
            "chatId": self.chat_id,
            "participants": [self.sender_id],
            "start": sent_at.astimezone(timezone.utc).isoformat(),
            "end": closes_at.astimezone(timezone.utc).isoformat(),
            "query": self._marker(receipt),
            "limit": 8,
            "attachments": False,
        }

    def matching_reply(self, messages: list[dict], *, receipt: str, sent_at: datetime,
                       closes_at: datetime) -> str | None:
        if len(messages) > 3:
            raise TurnDenied("Unexpected message result count")
        self.query(receipt=receipt, sent_at=sent_at, closes_at=closes_at)
        marker = self._marker(receipt)
        matches = []
        for message in messages:
            if not isinstance(message, dict):
                continue
            sender = message.get("sender")
            chat = message.get("isPartOf")
            if not isinstance(sender, dict) or not isinstance(chat, dict):
                continue
            if sender.get("@id") != self.sender_id or chat.get("@id") != self.chat_id:
                continue
            text = message.get("text")
            if not isinstance(text, str) or not text.startswith(marker):
                continue
            remainder = text[len(marker):]
            if not remainder or remainder[0] not in " \r\n\t":
                continue
            try:
                received = datetime.fromisoformat(message.get("createdAt", ""))
            except (TypeError, ValueError):
                continue
            if received.tzinfo is None or not sent_at <= received < closes_at:
                continue
            if len(remainder) > 2500 or any(
                not character.isprintable() and character not in "\r\n\t"
                for character in remainder
            ):
                continue
            reply = " ".join(remainder.split())
            if reply:
                matches.append(reply)
        if len(matches) > 1:
            raise TurnDenied("Ambiguous Dot reply")
        return matches[0] if matches else None

    @staticmethod
    def _marker(receipt: str) -> str:
        if len(receipt) not in {8, 43} or not receipt.isascii() or any(
            not (char.isalnum() or char in "_-") for char in receipt
        ):
            raise ValueError("Invalid relay receipt")
        return f"[v:{receipt}]" if len(receipt) == 8 else f"[Dot relay {receipt}]"

    @staticmethod
    def completion_marker(receipt: str) -> str:
        DotConversation._marker(receipt)
        return "∎" if len(receipt) == 8 else f"[Dot relay done {receipt}]"

    def outgoing_thread_root(self, messages, *, prompt, sent_at, delivered_at):
        """Resolve the exact tagged send, only when readback yields one UUID."""
        if len(messages) >= 8:
            return None
        matches = set()
        for message in messages:
            if not isinstance(message, dict) or message.get("text") != prompt:
                continue
            if not self._in_conversation(message, "me"):
                continue
            try:
                received = datetime.fromisoformat(message.get("createdAt", ""))
                identity = message["@id"]
                if received.tzinfo is None or not sent_at <= received < delivered_at:
                    continue
                if str(UUID(identity)).lower() != identity.lower():
                    return None
            except (AttributeError, KeyError, TypeError, ValueError):
                return None
            matches.add(identity)
        return next(iter(matches)) if len(matches) == 1 else None

    def _in_conversation(self, message, expected_sender):
        sender, chat = message.get("sender"), message.get("isPartOf")
        return (isinstance(sender, dict) and sender.get("@id") == expected_sender
                and isinstance(chat, dict) and chat.get("@id") == self.chat_id)

    def matching_parts(self, messages: list[dict], *, receipt: str, sent_at: datetime,
                       closes_at: datetime, thread_root=None, native_messages=()) -> list[tuple[str, str, bool]]:
        """Return fresh, pinned parts established by their tag or exact native thread root."""
        from hashlib import sha256
        if len(messages) > 8 or len(native_messages) > 8:
            raise TurnDenied("Unexpected message result count")
        self.query(receipt=receipt, sent_at=sent_at, closes_at=closes_at)
        marker = self._marker(receipt)
        done = self.completion_marker(receipt)
        parts = {}
        for message, native in [(row, False) for row in messages] + [(row, True) for row in native_messages]:
            if not isinstance(message, dict):
                continue
            if not self._in_conversation(message, self.sender_id):
                continue
            text = message.get("text")
            if not isinstance(text, str):
                continue
            if native:
                root = message.get("threadRoot")
                if thread_root is None or not isinstance(root, dict) or root.get("@id") != thread_root:
                    continue
            if text.startswith(marker):
                remainder = text[len(marker):]
                if not remainder or remainder[0] not in " \r\n\t":
                    continue
            elif native:
                remainder = text
            else:
                continue
            if not remainder or len(remainder) > 2700:
                continue
            if any(not c.isprintable() and c not in "\r\n\t" for c in remainder):
                continue
            try:
                received = datetime.fromisoformat(message.get("createdAt", ""))
            except (TypeError, ValueError):
                continue
            if received.tzinfo is None or not sent_at <= received < closes_at:
                continue
            remainder = remainder.strip()
            complete = remainder.endswith(done)
            if complete:
                remainder = remainder[:-len(done)].strip()
            if "[Dot relay" in remainder or "[v:" in remainder or len(remainder) > 2500:
                continue
            text = " ".join(remainder.split())
            identity = message.get("@id")
            if not isinstance(identity, str) or not identity or len(identity) > 512:
                if native:
                    continue
                identity = sha256((received.isoformat() + "\0" + text).encode()).hexdigest()
            part = (received, text, complete)
            if identity in parts and parts[identity] != part:
                raise TurnDenied("Conflicting Dot message identity")
            parts[identity] = part
        return [(identity, text, complete) for identity, (_, text, complete) in
                sorted(parts.items(), key=lambda item: (item[1][0], item[0]))]
