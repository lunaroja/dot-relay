import asyncio
from datetime import datetime, timedelta, timezone
import unittest

from messages_reply import DotConversation, ReplyLookupError, TurnDenied
from text_relay import DotTextRelay


class DotTextRelayTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_reply_uses_the_unique_outgoing_id_and_keeps_tag_fallback(self):
        conversation = DotConversation("one-dot-chat", "dot-sender")
        root = "9BD229F5-D19C-46B7-945A-B13363CBF57B"
        outbound = []
        playback = []

        async def send(chat, prompt):
            outbound.append(prompt)

        async def fetch(args):
            now = datetime.fromisoformat(args["start"])
            row = {"isPartOf": {"@id": "one-dot-chat"}, "sender": {"@id": "dot-sender"},
                   "createdAt": now.isoformat()}
            if "threadRootId" in args:
                self.assertEqual(args["threadRootId"], root)
                self.assertNotIn("query", args)
                self.assertFalse(args["attachments"])
                native = row | {"@id": "native", "threadRoot": {"@id": root}, "text": "Native first part."}
                return [native, native | {"@id": "wrong", "threadRoot": {"@id": "other"}, "text": "Wrong reply."}]
            return [
                row | {"@id": root, "sender": {"@id": "me"}, "text": outbound[0]},
                row | {"@id": "tagged", "createdAt": (now + timedelta(milliseconds=1)).isoformat(),
                       "text": args["query"] + " Tagged second part. ∎"},
            ]

        async def speak(text):
            playback.append(text)

        relay = DotTextRelay(conversation, send, fetch, speak, native_threads=True)
        await relay.ask("Synthetic question")
        self.assertEqual(playback, ["Native first part.", "Tagged second part."])

    async def test_native_lookup_failure_keeps_the_tagged_answer(self):
        conversation = DotConversation("one-dot-chat", "dot-sender")
        root = "9BD229F5-D19C-46B7-945A-B13363CBF57B"
        outbound = []
        playback = []

        async def send(chat, prompt):
            outbound.append(prompt)

        async def fetch(args):
            if "threadRootId" in args:
                raise ReplyLookupError("Unavailable")
            row = {"isPartOf": {"@id": "one-dot-chat"}, "createdAt": args["start"]}
            return [row | {"@id": root, "sender": {"@id": "me"}, "text": outbound[0]},
                    row | {"@id": "tagged", "sender": {"@id": "dot-sender"},
                           "text": args["query"] + " Tagged answer. ∎"}]

        async def speak(text):
            playback.append(text)

        relay = DotTextRelay(conversation, send, fetch, speak, native_threads=True)
        await relay.ask("Synthetic question")
        self.assertEqual(playback, ["Tagged answer."])

    async def test_one_signed_in_conversation_answers_without_repeating(self):
        outbound = []
        playback = []
        conversation = DotConversation("one-dot-chat", "dot-sender")

        async def send(chat, prompt):
            outbound.append((chat, prompt))

        async def fetch(args):
            self.assertEqual(args["chatId"], "one-dot-chat")
            self.assertFalse(args["attachments"])
            self.assertTrue(outbound and outbound[0][1].endswith(args["query"]))
            return [{
                "sender": {"@id": "dot-sender"},
                "isPartOf": {"@id": "one-dot-chat"},
                "createdAt": datetime.now(timezone.utc).isoformat(),
                "text": args["query"] + " Synthetic answer " + conversation.completion_marker(args["query"].removeprefix("[v:").removeprefix("[Dot relay ")[:-1]),
            }]

        async def speak(text):
            playback.append(text)

        relay = DotTextRelay(conversation, send, fetch, speak)
        await relay.ask("Synthetic question")
        self.assertEqual(len(outbound), 1)
        self.assertEqual(playback, ["Synthetic answer"])

    async def test_unrelated_reply_never_reaches_playback(self):
        async def send(*_):
            pass

        async def fetch(args):
            return [{
                "sender": {"@id": "other-sender"},
                "isPartOf": {"@id": "one-dot-chat"},
                "createdAt": datetime.now(timezone.utc).isoformat(),
                "text": args["query"] + " Must not speak this",
            }]

        async def speak(text):
            self.fail(f"Unexpected playback: {text}")

        relay = DotTextRelay(DotConversation("one-dot-chat", "dot-sender"), send, fetch, speak, seconds=.2)
        with self.assertRaises(TimeoutError):
            await relay.ask("Synthetic question")
        with self.assertRaises(TurnDenied):
            await relay.ask("")

    async def test_progress_then_delayed_answer_is_spoken_once(self):
        conversation = DotConversation("one-dot-chat", "dot-sender")
        playback = []
        calls = 0
        def message(args, key, text):
            return {"@id": key, "sender": {"@id": "dot-sender"},
                    "isPartOf": {"@id": "one-dot-chat"},
                    "createdAt": datetime.now(timezone.utc).isoformat(), "text": args["query"] + " " + text}
        async def send(*_): pass
        async def fetch(args):
            nonlocal calls
            calls += 1
            progress = message(args, "progress", "I’ll check the weather.")
            if calls < 3:
                return [progress]
            return [progress, message(args, "answer", "It is sunny. " + conversation.completion_marker(args["query"].removeprefix("[v:").removeprefix("[Dot relay ")[:-1]))]
        async def speak(text): playback.append(text)
        relay = DotTextRelay(conversation, send, fetch, speak, seconds=1, poll_seconds=.01)
        await relay.ask("What is the weather?")
        self.assertEqual(playback, ["It is sunny."])
        self.assertEqual(calls, 3)

    async def test_continuations_are_ordered_and_not_repeated_during_playback(self):
        from datetime import timedelta
        conversation = DotConversation("one-dot-chat", "dot-sender")
        playback = []
        rows = []
        async def send(*_): pass
        async def fetch(args):
            if not rows:
                now = datetime.now(timezone.utc)
                for index, body in enumerate(["First part.", "Second part."]):
                    rows.append({"@id": str(index), "sender": {"@id": "dot-sender"},
                        "isPartOf": {"@id": "one-dot-chat"},
                        "createdAt": (now + timedelta(microseconds=index)).isoformat(),
                        "text": args["query"] + " " + body + (" " + conversation.completion_marker(args["query"].removeprefix("[v:").removeprefix("[Dot relay ")[:-1]) if index else "")})
                return rows[:1]
            return list(reversed(rows))
        async def speak(text): playback.append(text); await asyncio.sleep(.02)
        relay = DotTextRelay(conversation, send, fetch, speak, seconds=1, poll_seconds=.01)
        await relay.ask("Give two parts")
        self.assertEqual(playback, ["First part.", "Second part."])

    async def test_legacy_reply_without_done_tag_keeps_followup_window(self):
        conversation = DotConversation("one-dot-chat", "dot-sender")
        playback = []
        row = None
        async def send(*_): pass
        async def fetch(args):
            nonlocal row
            if row is None:
                row = {"@id": "legacy", "sender": {"@id": "dot-sender"},
                    "isPartOf": {"@id": "one-dot-chat"},
                    "createdAt": datetime.now(timezone.utc).isoformat(), "text": args["query"] + " Answer."}
            return [row]
        async def speak(text): playback.append(text)
        relay = DotTextRelay(conversation, send, fetch, speak, seconds=1, poll_seconds=.01, followup_seconds=.03)
        await relay.ask("Question")
        self.assertEqual(playback, ["Answer."])

    async def test_playback_can_finish_after_reply_arrival_window(self):
        conversation = DotConversation("one-dot-chat", "dot-sender")
        playback = []
        async def send(*_): pass
        async def fetch(args):
            return [{"sender": {"@id": "dot-sender"}, "isPartOf": {"@id": "one-dot-chat"},
                     "createdAt": (datetime.fromisoformat(args["start"]) + timedelta(milliseconds=1)).isoformat(),
                     "text": args["query"] + " Answer. " + conversation.completion_marker(args["query"].removeprefix("[v:").removeprefix("[Dot relay ")[:-1])}]
        async def speak(text): await asyncio.sleep(.05); playback.append(text)
        relay = DotTextRelay(conversation, send, fetch, speak, seconds=.02)
        await relay.ask("Question")
        self.assertEqual(playback, ["Answer."])

    def test_progress_filter_preserves_an_actual_answer(self):
        from text_relay import is_progress_message
        self.assertTrue(is_progress_message("I’ll check the weather."))
        self.assertTrue(is_progress_message("Let me look that up."))
        self.assertFalse(is_progress_message("I’ll check the weather. It is sunny and 70 degrees."))
        self.assertFalse(is_progress_message("It is sunny and 70 degrees."))

    async def test_outgoing_history_contains_only_question_and_short_tracking_id(self):
        import re
        conversation = DotConversation("one-dot-chat", "dot-sender")
        outbound = []
        async def send(chat, text): outbound.append(text)
        async def fetch(args):
            return [{"@id": "short-answer", "sender": {"@id": "dot-sender"},
                "isPartOf": {"@id": "one-dot-chat"}, "createdAt": datetime.now(timezone.utc).isoformat(),
                "text": args["query"] + " Answer. ∎"}]
        async def speak(text): self.assertEqual(text, "Answer.")
        relay = DotTextRelay(conversation, send, fetch, speak)
        await relay.ask("Who is coming tomorrow?")
        self.assertRegex(outbound[0], r"^Who is coming tomorrow\? \[v:[A-Za-z0-9_-]{8}\]$")
        self.assertNotIn("120", outbound[0])
        self.assertNotIn("Use your tools", outbound[0])
