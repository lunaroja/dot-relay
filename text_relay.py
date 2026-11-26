"""Run one voice request through an enrolled Dot text conversation."""

import asyncio
import re
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe

from messages_reply import MAX_REPLY_SECONDS, DotConversation, ReplyLookupError, TurnDenied


class DotTextRelay:
    def __init__(self, conversation, send, fetch, speak, *, seconds=MAX_REPLY_SECONDS,
                 followup_seconds=15, poll_seconds=1, native_threads=False):
        if not 0 < seconds <= MAX_REPLY_SECONDS:
            raise ValueError(f"The reply window must be between 0 and {MAX_REPLY_SECONDS} seconds")
        self.conversation: DotConversation = conversation
        self.send = send
        self.fetch = fetch
        self.speak = speak
        self.seconds = seconds
        if not 0 < followup_seconds <= MAX_REPLY_SECONDS or not 0 < poll_seconds <= 5:
            raise ValueError("Invalid follow-up timing")
        self.followup_seconds = followup_seconds
        self.poll_seconds = poll_seconds
        self.native_threads = native_threads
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
        # A short correlation ID, not an authorization credential. Chat, sender
        # and time bounds remain mandatory on every received part.
        receipt = token_urlsafe(6)
        marker = self.conversation._marker(receipt)
        # Dot retains the standing voice protocol; history contains the question,
        # not repeated style instructions or transport documentation.
        prompt = f"{text} {marker}"
        sent_at = datetime.now(timezone.utc).replace(microsecond=0)
        closes_at = sent_at + timedelta(seconds=self.seconds)
        clock = asyncio.get_running_loop().time
        started = clock()
        deadline = started + self.seconds
        stage = "send"
        try:
            await asyncio.wait_for(self.send(self.conversation.chat_id, prompt), timeout=max(0, deadline - clock()))
            delivered = clock()
            print(f"Dot timing: send={delivered - started:.2f}s", flush=True)
            stage = "reply lookup"
            bounds = {"receipt": receipt, "sent_at": sent_at, "closes_at": closes_at}
            query = self.conversation.query(**bounds)
            seen = set()
            spoken_characters = 0
            last_answer = None
            first_answer = True
            native_threads = self.native_threads
            sent_readback_end = min(closes_at, sent_at + timedelta(seconds=15))
            while True:
                remaining = deadline - clock()
                if remaining <= 0:
                    if last_answer is not None:
                        return
                    raise TimeoutError("No substantive Dot reply in the turn window")
                rows = await asyncio.wait_for(self.fetch(query), timeout=remaining)
                root = None
                native_rows = []
                if native_threads and deadline > clock():
                    root = self.conversation.outgoing_thread_root(
                        rows, prompt=prompt, sent_at=sent_at, delivered_at=sent_readback_end,
                    )
                    if root:
                        native_query = {key: value for key, value in query.items() if key != "query"}
                        native_query["threadRootId"] = root
                        try:
                            native_rows = await asyncio.wait_for(
                                self.fetch(native_query), timeout=min(2, deadline - clock()),
                            )
                        except (ReplyLookupError, TimeoutError):
                            native_threads = False
                parts = self.conversation.matching_parts(
                    rows, **bounds, thread_root=root, native_messages=native_rows,
                )
                for identity, reply, complete in parts:
                    if identity in seen:
                        continue
                    if len(seen) >= 8:
                        raise TurnDenied("Too many Dot reply parts")
                    seen.add(identity)
                    progress = is_progress_message(reply)
                    if reply and not progress:
                        spoken_characters += len(reply)
                        if spoken_characters > 2500:
                            raise TurnDenied("Dot reply exceeds turn limit")
                        if first_answer:
                            print(f"Dot timing: reply_wait={clock() - delivered:.2f}s", flush=True)
                            first_answer = False
                        stage = "playback"
                        await self.speak(reply)
                        stage = "reply lookup"
                        last_answer = clock()
                    # A progress-only message cannot finish the turn, even if tagged done.
                    if complete and not progress and last_answer is not None:
                        return
                # Older Dot replies may omit the completion tag. Keep listening for
                # tagged continuations for a bounded quiet interval after playback.
                if last_answer is not None and clock() - last_answer >= self.followup_seconds:
                    return
                await asyncio.sleep(min(self.poll_seconds, max(0, deadline - clock())))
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
