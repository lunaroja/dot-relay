from datetime import datetime, timedelta, timezone
import unittest

from messages_reply import DotConversation, TurnDenied


class MessagesReplyTest(unittest.TestCase):
    root = "9BD229F5-D19C-46B7-945A-B13363CBF57B"

    def setUp(self):
        self.chat = DotConversation("enrolled-chat", "synthetic-dot")
        self.start = datetime.now(timezone.utc).replace(microsecond=0)
        self.end = self.start + timedelta(seconds=45)
        self.bounds = dict(start=self.start, end=self.end)
        self.reply = {
            "@id": "first",
            "sender": {"@id": "synthetic-dot"},
            "isPartOf": {"@id": "enrolled-chat"},
            "threadRoot": {"@id": self.root},
            "createdAt": self.start.isoformat(),
            "text": "Synthetic answer.",
        }
        self.outgoing = self.reply | {"@id": self.root, "sender": {"@id": "me"}, "text": "Question?"}

    def test_query_is_time_chat_and_count_bounded(self):
        args = self.chat.query(**self.bounds)
        self.assertEqual(args, {
            "chatId": "enrolled-chat", "participants": ["synthetic-dot"],
            "start": self.start.isoformat(), "end": self.end.isoformat(), "limit": 8, "attachments": False,
        })
        with self.assertRaises(ValueError):
            self.chat.query(start=self.start, end=self.start + timedelta(seconds=91))

    def test_only_exact_outgoing_rows_within_the_window_count(self):
        foreign = self.outgoing | {"isPartOf": {"@id": "elsewhere"}}
        late = self.outgoing | {"createdAt": self.end.isoformat()}
        self.assertEqual(
            self.chat.outgoing_ids([foreign, self.reply, late, self.outgoing],
                                   text="Question?", **self.bounds),
            {self.root},
        )
        self.assertEqual(self.chat.outgoing_ids([self.outgoing], text="Question", **self.bounds), set())
        with self.assertRaises(TurnDenied):
            self.chat.outgoing_ids([self.outgoing] * 8, text="Question?", **self.bounds)
        with self.assertRaises(TurnDenied):
            self.chat.outgoing_ids([self.outgoing | {"@id": None}], text="Question?", **self.bounds)

    def test_native_parts_are_scoped_ordered_and_deduplicated(self):
        second = self.reply | {
            "@id": "second", "createdAt": (self.start + timedelta(seconds=1)).isoformat(),
            "text": "First line.\nSecond line. ∎",
        }
        parts = self.chat.matching_parts(
            [second, self.reply, self.reply], thread_root=self.root, **self.bounds,
        )
        self.assertEqual(parts, [
            ("first", "Synthetic answer.", False), ("second", "First line. Second line.", True),
        ])
        for invalid in (
            second | {"sender": {"@id": "other"}},
            second | {"isPartOf": {"@id": "other"}},
            second | {"threadRoot": None},
            second | {"threadRoot": {"@id": "other"}},
            second | {"createdAt": self.end.isoformat()},
            second | {"@id": None},
            second | {"text": "bad\x00text"},
        ):
            self.assertEqual(self.chat.matching_parts([invalid], thread_root=self.root, **self.bounds), [])
