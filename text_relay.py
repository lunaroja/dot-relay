"""Run one voice request through an enrolled Dot text conversation."""

import asyncio
import re
from datetime import datetime, timedelta, timezone

from messages_reply import MAX_REPLY_SECONDS, MESSAGE_LIMIT, DotConversation, TurnDenied

SEND_LOOKUP_SECONDS = 15


class DotTextRelay:
    def __init__(self, conversation, send, fetch, speak, *, seconds=MAX_REPLY_SECONDS,
                 followup_seconds=15, poll_seconds=1):
        if not 0 < seconds <= MAX_REPLY_SECONDS:
            raise ValueError("Invalid reply window")
        if not 0 < followup_seconds <= MAX_REPLY_SECONDS or not 0 < poll_seconds <= 5:
            raise ValueError("Invalid follow-up timing")
        self.conversation: DotConversation = conversation
        self.send = send
        self.fetch = fetch
        self.speak = speak
        self.seconds = seconds
        self.followup_seconds = followup_seconds
        self.poll_seconds = poll_seconds
        self._busy = False

    async def ask(self, text: str) -> None:
        if not isinstance(text, str) or not text.strip() or not text.isprintable() or len(text) > 1500:
            raise TurnDenied("Invalid speech text")
        if self._busy:
            raise TurnDenied("The puck already has an active request")
        self._busy = True
        try:
            await self._run_turn(text.strip())
        finally:
            self._busy = False

    async def _run_turn(self, text: str) -> None:
        # iMCP timestamps are reported at second precision. Snapshot existing
        # matches in that same window before sending, including same-second rows.
        start = datetime.now(timezone.utc).replace(microsecond=0)
        end = start + timedelta(seconds=self.seconds)
        readback_seconds = min(self.seconds, SEND_LOOKUP_SECONDS)
        readback_end = start + timedelta(seconds=readback_seconds)
        lookup = self.conversation.query(start=start, end=readback_end) | {"query": text}
        clock = asyncio.get_running_loop().time
        deadline = clock() + self.seconds
        readback_deadline = clock() + readback_seconds

        async def outgoing_ids(timeout):
            rows = await asyncio.wait_for(self.fetch(lookup), timeout=timeout)
            return self.conversation.outgoing_ids(rows, text=text, start=start, end=readback_end)

        stage = "pre-send lookup"
        try:
            baseline = await outgoing_ids(readback_deadline - clock())
            stage = "send"
            before_send = clock()
            await asyncio.wait_for(self.send(self.conversation.chat_id, text),
                                   timeout=readback_deadline - clock())
            delivered = clock()
            print(f"Dot timing: send={delivered - before_send:.2f}s", flush=True)
            stage = "sent message lookup"
            root = None
            while readback_deadline > clock():
                new_ids = (await outgoing_ids(readback_deadline - clock())) - baseline
                if len(new_ids) > 1 or (root is not None and new_ids != {root}):
                    raise TurnDenied("Ambiguous outgoing message")
                if root is not None:
                    break
                root = next(iter(new_ids), None)
                await asyncio.sleep(min(self.poll_seconds, max(0, readback_deadline - clock())))
            else:
                raise TimeoutError("No confirmed outgoing message in the send window")

            stage = "reply lookup"
            query = self.conversation.query(start=start, end=end) | {"threadRootId": root}
            seen = set()
            spoken_characters = 0
            last_answer = None
            while deadline > clock():
                rows = await asyncio.wait_for(self.fetch(query), timeout=deadline - clock())
                parts = self.conversation.matching_parts(rows, thread_root=root, start=start, end=end)
                batch_complete = False
                for identity, reply, complete in parts:
                    if identity in seen:
                        continue
                    if len(seen) >= MESSAGE_LIMIT:
                        raise TurnDenied("Too many Dot reply parts")
                    seen.add(identity)
                    progress = is_progress_message(reply)
                    if reply and not progress:
                        spoken_characters += len(reply)
                        if spoken_characters > 2500:
                            raise TurnDenied("Dot reply exceeds turn limit")
                        if last_answer is None:
                            stage = "sent message confirmation"
                            current = (await outgoing_ids(deadline - clock())) - baseline
                            if current != {root}:
                                raise TurnDenied("Ambiguous outgoing message")
                            print(f"Dot timing: reply_wait={clock() - delivered:.2f}s", flush=True)
                        stage = "playback"
                        await self.speak(reply)
                        stage = "reply lookup"
                        last_answer = clock()
                    if complete and not progress and last_answer is not None:
                        batch_complete = True
                if batch_complete:
                    return
                if last_answer is not None and clock() - last_answer >= self.followup_seconds:
                    return
                await asyncio.sleep(min(self.poll_seconds, max(0, deadline - clock())))
            if last_answer is None:
                raise TimeoutError("No substantive native Dot reply in the turn window")
        except (RuntimeError, TimeoutError, TurnDenied):
            print(f"Dot turn stopped during {stage}.", flush=True)
            raise


def is_progress_message(text: str) -> bool:
    """Suppress short English promises, not substantive answers following them."""
    return bool(re.fullmatch(
        r"(?:(?:I['’]ll|I will|Let me) (?:check|look|search|find|get)|(?:Checking|Looking up|Searching))"
        r"[^.!?]{0,150}[.!]?",
        text, flags=re.IGNORECASE,
    ))
