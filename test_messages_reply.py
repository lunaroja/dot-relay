from datetime import datetime, timedelta, timezone
import unittest

from messages_reply import DotConversation, TurnDenied
from secrets import token_urlsafe


class MessagesReplyTest(unittest.TestCase):
    def setUp(self):
        self.chat = DotConversation("enrolled-chat", "synthetic-dot")
        self.receipt = token_urlsafe(32)
        self.start = datetime.now(timezone.utc).replace(microsecond=0)
        self.end = self.start + timedelta(seconds=45)
        self.message = {
            "sender": {"@id": "synthetic-dot"},
            "isPartOf": {"@id": "enrolled-chat"},
            "createdAt": (self.start + timedelta(seconds=1)).isoformat(),
            "text": f"[Dot relay {self.receipt}] Synthetic answer",
        }

    def match(self, *messages):
        return self.chat.matching_reply(
            list(messages), receipt=self.receipt, sent_at=self.start, closes_at=self.end
        )

    def test_query_cannot_read_an_entire_mailbox(self):
        args = self.chat.query(receipt=self.receipt, sent_at=self.start, closes_at=self.end)
        self.assertEqual(args["chatId"], "enrolled-chat")
        self.assertEqual(args["participants"], ["synthetic-dot"])
        self.assertFalse(args["attachments"])
        self.assertEqual(args["limit"], 8)

    def test_only_exact_fresh_reply_in_the_pinned_chat_matches(self):
        self.assertIsNone(self.match(self.message | {"sender": {"@id": "me"}}))
        self.assertIsNone(self.match(self.message | {"isPartOf": {"@id": "different-chat"}}))
        self.assertIsNone(self.match(self.message | {"createdAt": self.end.isoformat()}))
        self.assertIsNone(self.match(self.message | {"text": "Unsolicited update"}))
        self.assertEqual(self.match(self.message), "Synthetic answer")
        with self.assertRaises(TurnDenied):
            self.match(self.message, self.message)

    def test_multiline_list_after_exact_tag_is_spoken(self):
        marker = self.chat._marker(self.receipt)
        message = self.message | {"text": f"{marker}\n1. Tested the relay.\n2. Verified playback."}
        self.assertEqual(self.match(message), "1. Tested the relay. 2. Verified playback.")
        self.assertIsNone(self.match(message | {"text": f"{marker}unexpected separator"}))
        self.assertIsNone(self.match(message | {"text": f"{marker} Test\x00message"}))

    def test_long_request_can_use_the_extended_reply_window(self):
        self.end = self.start + timedelta(seconds=90)
        message = self.message | {"createdAt": (self.start + timedelta(seconds=65)).isoformat()}
        self.assertEqual(self.match(message), "Synthetic answer")

    def test_multiple_parts_are_scoped_ordered_and_deduplicated(self):
        done = self.chat.completion_marker(self.receipt)
        first = self.message | {"@id": "first"}
        second = self.message | {"@id": "second", "createdAt": (self.start + timedelta(seconds=2)).isoformat(),
            "text": self.chat._marker(self.receipt) + " Follow-up answer " + done}
        parts = self.chat.matching_parts([second, first, first], receipt=self.receipt, sent_at=self.start, closes_at=self.end)
        self.assertEqual(parts, [("first", "Synthetic answer", False), ("second", "Follow-up answer", True)])
        for invalid in [second | {"sender": {"@id": "other"}}, second | {"isPartOf": {"@id": "other"}},
                        second | {"createdAt": self.end.isoformat()}, second | {"text": "Untagged continuation"}]:
            self.assertEqual(self.chat.matching_parts([invalid], receipt=self.receipt, sent_at=self.start, closes_at=self.end), [])

    def test_other_turn_completion_marker_never_reaches_audio(self):
        wrong = self.message | {"text": self.message["text"] + " " + self.chat.completion_marker(token_urlsafe(32))}
        self.assertEqual(self.chat.matching_parts([wrong], receipt=self.receipt, sent_at=self.start, closes_at=self.end), [])
        with self.assertRaises(TurnDenied):
            self.chat.matching_parts([self.message] * 9, receipt=self.receipt, sent_at=self.start, closes_at=self.end)

    def test_compact_protocol_remains_scoped_and_strips_transport_symbols(self):
        receipt = token_urlsafe(6)
        tagged = self.message | {"@id": "compact", "text": self.chat._marker(receipt) + " Actual answer. ∎"}
        parts = self.chat.matching_parts([tagged], receipt=receipt, sent_at=self.start, closes_at=self.end)
        self.assertEqual(parts, [("compact", "Actual answer.", True)])
        self.assertEqual(self.chat.matching_parts([tagged], receipt=token_urlsafe(6), sent_at=self.start, closes_at=self.end), [])
        with self.assertRaises(ValueError): self.chat._marker("bad id!!")

    def test_outgoing_root_requires_unique_exact_sent_message_in_the_enrolled_chat(self):
        root = "9BD229F5-D19C-46B7-945A-B13363CBF57B"
        other = "E8DD0BA9-EFE8-406B-86E9-C86F5609A6F4"
        outgoing = self.message | {"@id": root, "sender": {"@id": "me"}}
        bounds = dict(prompt=outgoing["text"], sent_at=self.start,
                      delivered_at=self.start + timedelta(seconds=15))
        self.assertEqual(self.chat.outgoing_thread_root([outgoing], **bounds), root)
        self.assertIsNone(self.chat.outgoing_thread_root([outgoing, outgoing | {"@id": other}], **bounds))
        self.assertIsNone(self.chat.outgoing_thread_root([outgoing] * 8, **bounds))
        for row in [outgoing | {"sender": {"@id": "synthetic-dot"}},
                    outgoing | {"isPartOf": {"@id": "different-chat"}},
                    outgoing | {"createdAt": self.end.isoformat()},
                    outgoing | {"text": outgoing["text"] + " extra"}]:
            self.assertIsNone(self.chat.outgoing_thread_root([row], **bounds))

    def test_threaded_reply_still_requires_pinned_sender_chat_window_and_message_id(self):
        root = "9BD229F5-D19C-46B7-945A-B13363CBF57B"
        native = self.message | {"@id": "part", "text": "Native answer.", "threadRoot": {"@id": root}}
        bounds = dict(receipt=self.receipt, sent_at=self.start, closes_at=self.end, thread_root=root)
        self.assertEqual(self.chat.matching_parts([], native_messages=[native], **bounds),
                         [("part", "Native answer.", False)])
        for row in [native | {"sender": {"@id": "other"}},
                    native | {"isPartOf": {"@id": "different-chat"}},
                    native | {"createdAt": self.end.isoformat()},
                    native | {"@id": None}, native | {"threadRoot": None}]:
            self.assertEqual(self.chat.matching_parts([], native_messages=[row], **bounds), [])
