import asyncio
from datetime import datetime, timedelta
import unittest

from messages_reply import DotConversation, ReplyLookupError, TurnDenied
from text_relay import DotTextRelay, is_progress_message


class DotTextRelayTest(unittest.IsolatedAsyncioTestCase):
    root = "9BD229F5-D19C-46B7-945A-B13363CBF57B"
    old = "E8DD0BA9-EFE8-406B-86E9-C86F5609A6F4"
    alternate = "9ED40081-6887-4D7A-BA4E-95DC623AF966"

    def setUp(self):
        self.chat = DotConversation("one-dot-chat", "dot-sender")
        self.outbound = []
        self.playback = []
        self.readbacks = 0

    async def send(self, chat, prompt):
        self.outbound.append((chat, prompt))

    async def speak(self, text):
        self.playback.append(text)

    def relay(self, fetch, **kwargs):
        return DotTextRelay(self.chat, self.send, fetch, self.speak,
                            seconds=kwargs.pop("seconds", 1), poll_seconds=.01, **kwargs)

    def outgoing(self, args, message_id):
        return {"@id": message_id, "sender": {"@id": "me"},
                "isPartOf": {"@id": self.chat.chat_id},
                "createdAt": args["start"], "text": args["query"]}

    def reply(self, args, message_id="answer", text="Synthetic answer. ∎", offset=0):
        return {"@id": message_id, "sender": {"@id": self.chat.sender_id},
                "isPartOf": {"@id": self.chat.chat_id},
                "createdAt": (datetime.fromisoformat(args["start"]) + timedelta(milliseconds=offset)).isoformat(),
                "threadRoot": {"@id": self.root}, "text": text}

    def readback(self, args):
        self.readbacks += 1
        previous = self.outgoing(args, self.old)
        return [previous, self.outgoing(args, self.root)] if self.outbound else [previous]

    async def test_plain_question_and_same_second_previous_send(self):
        async def fetch(args):
            self.assertEqual(args["chatId"], self.chat.chat_id)
            self.assertFalse(args["attachments"])
            if "threadRootId" in args:
                self.assertEqual(args["threadRootId"], self.root)
                self.assertNotIn("query", args)
                return [self.reply(args)]
            self.assertEqual(args["query"], "Synthetic question?")
            return self.readback(args)

        await self.relay(fetch).ask("  Synthetic question?  ")
        self.assertEqual(self.outbound, [(self.chat.chat_id, "Synthetic question?")])
        self.assertEqual(self.playback, ["Synthetic answer."])

    async def test_late_duplicate_is_rejected_before_playback(self):
        async def fetch(args):
            if "threadRootId" in args:
                return [self.reply(args)]
            rows = self.readback(args)
            if self.readbacks >= 4:
                rows.append(self.outgoing(args, self.alternate))
            return rows

        with self.assertRaisesRegex(TurnDenied, "Ambiguous"):
            await self.relay(fetch).ask("Question?")
        self.assertEqual(self.playback, [])
        self.assertEqual(len(self.outbound), 1)

    async def test_incomplete_snapshot_aborts_before_send(self):
        async def fetch(args):
            return [self.outgoing(args, self.old)] * 8

        with self.assertRaisesRegex(TurnDenied, "result limit"):
            await self.relay(fetch).ask("Question?")
        self.assertEqual(self.outbound, [])

    async def test_no_outgoing_match_stops_without_resending(self):
        async def fetch(args):
            self.assertNotIn("threadRootId", args)
            return [self.outgoing(args, self.old)]

        with self.assertRaises(TimeoutError):
            await self.relay(fetch, seconds=.05).ask("Question?")
        self.assertEqual(len(self.outbound), 1)
        self.assertEqual(self.playback, [])

    async def test_unthreaded_reply_is_silent(self):
        async def fetch(args):
            if "threadRootId" in args:
                return [self.reply(args) | {"threadRoot": None}]
            return self.readback(args)

        with self.assertRaises(TimeoutError):
            await self.relay(fetch, seconds=.06).ask("Question?")
        self.assertEqual(self.playback, [])

    async def test_unavailable_native_lookup_does_not_retry_send(self):
        async def fetch(args):
            if "threadRootId" in args:
                raise ReplyLookupError("Reader unavailable")
            return self.readback(args)

        with self.assertRaises(ReplyLookupError):
            await self.relay(fetch).ask("Question?")
        self.assertEqual(len(self.outbound), 1)
        self.assertEqual(self.playback, [])

    async def test_progress_and_continuations_are_spoken_once(self):
        polls = 0

        async def fetch(args):
            nonlocal polls
            if "threadRootId" not in args:
                return self.readback(args)
            polls += 1
            progress = self.reply(args, "progress", "I'll check the weather. ∎")
            if polls == 1:
                return [progress]
            first = self.reply(args, "first", "It is sunny.", offset=1)
            second = self.reply(args, "second", "With a light breeze. ∎", offset=2)
            return [progress, first] if polls == 2 else [second, first, progress]

        await self.relay(fetch).ask("What is the weather?")
        self.assertEqual(self.playback, ["It is sunny.", "With a light breeze."])

    async def test_quiet_interval_works_without_a_completion_symbol(self):
        async def fetch(args):
            return [self.reply(args, text="Answer.")] if "threadRootId" in args else self.readback(args)

        await self.relay(fetch, followup_seconds=.03).ask("Question?")
        self.assertEqual(self.playback, ["Answer."])

    async def test_same_second_parts_use_reader_order_not_message_ids(self):
        low = "00000000-0000-0000-0000-000000000000"
        high = "FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF"
        for first_id, final_id in ((high, low), (low, high)):
            with self.subTest(first_id=first_id):
                self.setUp()

                async def fetch(args):
                    if "threadRootId" not in args:
                        return self.readback(args)
                    # iMCP preserves the database's newest-first ordering even
                    # when the serialized timestamps round to the same second.
                    first = self.reply(args, first_id, "First part.")
                    final = self.reply(args, final_id, "Final part. ∎")
                    return [final, first, first]

                await self.relay(fetch).ask("Question?")
                self.assertEqual(self.playback, ["First part.", "Final part."])
                self.assertEqual(len(self.outbound), 1)

    async def test_completion_does_not_discard_other_parts_in_the_batch(self):
        async def fetch(args):
            if "threadRootId" not in args:
                return self.readback(args)
            return [self.reply(args, "later", "Another part.", offset=1),
                    self.reply(args, "done", "Answer. ∎")]

        await self.relay(fetch).ask("Question?")
        self.assertEqual(self.playback, ["Answer.", "Another part."])

    async def test_playback_can_finish_after_reply_window(self):
        async def fetch(args):
            return [self.reply(args)] if "threadRootId" in args else self.readback(args)

        async def slow_speak(text):
            await asyncio.sleep(.1)
            await self.speak(text)

        relay = self.relay(fetch, seconds=.06)
        relay.speak = slow_speak
        await relay.ask("Question?")
        self.assertEqual(self.playback, ["Synthetic answer."])

    def test_progress_filter_preserves_an_actual_answer(self):
        self.assertTrue(is_progress_message("I’ll check the weather."))
        self.assertFalse(is_progress_message("I’ll check the weather. It is sunny and 70 degrees."))
