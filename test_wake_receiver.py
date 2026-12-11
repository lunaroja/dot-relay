import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aioesphomeapi import VoiceAssistantWakeWordAudio

import wake_receiver


class Puck:
    def __init__(self):
        self.events = []
        self.selections = []

    async def set_voice_assistant_configuration(self, words):
        self.selections.append(list(words))

    def send_voice_assistant_event(self, event, _data):
        self.events.append(event)


class WakeReceiverTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.puck = Puck()
        self.relay = SimpleNamespace(ask=AsyncMock())
        self.receiver = wake_receiver.WakeReceiver(
            self.puck, self.relay, wake_phrase="Hey Dot",
            additional_wake_phrases=("Hey Jarvis",)
        )
        self.addAsyncCleanup(self.receiver.close)

    async def start_turn(self):
        result = await self.receiver.start(
            "", 0, None, "Hey Dot",
            VoiceAssistantWakeWordAudio(wake_word_id="hey_dot", audio_bytes=3200),
        )
        self.assertEqual(result, 0)
        task = self.receiver._turn
        await self.receiver.audio(bytes(3200), None)
        return task

    async def test_rejected_phrase_rearms_and_next_question_is_sent_once(self):
        with patch.object(
            wake_receiver,
            "transcribe",
            AsyncMock(side_effect=["Hey Doc.", "Hey Dot.", "Hey Dot, what time is it?"]),
        ):
            rejected = await self.start_turn()
            await rejected
            self.relay.ask.assert_not_awaited()
            self.assertIsNone(self.receiver._pcm)
            self.assertEqual(
                self.puck.events,
                [wake_receiver.Event.VOICE_ASSISTANT_WAKE_WORD_REJECTED],
            )

            accepted = await self.start_turn()
            await self.receiver._verification
            await self.receiver.stop(False)
            await accepted

        self.relay.ask.assert_awaited_once_with("what time is it?")
        self.assertIsNone(self.receiver._turn)
        self.assertFalse(self.receiver._wake_pcm)

    async def test_abort_during_verification_does_not_confirm_or_send(self):
        with patch.object(
            wake_receiver, "transcribe", AsyncMock(return_value="Hey Dot, hello.")
        ):
            task = await self.start_turn()
            await self.receiver.stop(True)
            await asyncio.gather(task, return_exceptions=True)
        self.relay.ask.assert_not_awaited()
        self.assertNotIn(
            wake_receiver.Event.VOICE_ASSISTANT_WAKE_WORD_END, self.puck.events
        )
        self.assertIsNone(self.receiver._turn)
        self.assertFalse(self.receiver._wake_pcm)

    async def test_jarvis_still_answers_after_dot_rejection_without_phrase_verification(self):
        command = bytes(3200)
        with patch.object(
            wake_receiver,
            "transcribe",
            AsyncMock(side_effect=["Hey Doc.", "What time is it?"]),
        ) as transcribe:
            rejected = await self.start_turn()
            await rejected
            result = await self.receiver.start(
                "", 0, None, "Hey Jarvis",
                VoiceAssistantWakeWordAudio(wake_word_id="hey_jarvis", audio_bytes=3200),
            )
            self.assertEqual(result, 0)
            task = self.receiver._turn
            self.assertTrue(self.receiver._verified)
            self.assertIsNone(self.receiver._verification)
            await self.receiver.audio(bytes([1, 0]) * 1600 + command, None)
            await self.receiver.stop(False)
            await task
        self.relay.ask.assert_awaited_once_with("What time is it?")
        self.assertEqual(transcribe.await_args.args, (command,))
        self.assertFalse(self.receiver._wake_pcm)

    async def test_dot_is_paused_during_jarvis_reply_and_restored_after_playback(self):
        replying = asyncio.Event()
        finish = asyncio.Event()

        async def wait_for_playback(_question):
            replying.set()
            await finish.wait()

        self.relay.ask.side_effect = wait_for_playback
        with patch.object(
            wake_receiver, "transcribe", AsyncMock(return_value="What time is it?")
        ):
            await self.receiver.start("", 0, None, "Hey Jarvis")
            task = self.receiver._turn
            await self.receiver.audio(bytes(3200), None)
            await self.receiver.stop(False)
            await asyncio.wait_for(replying.wait(), timeout=1)
            self.assertEqual(self.puck.selections[-1], ["hey_jarvis"])
            finish.set()
            await task
        self.assertEqual(self.puck.selections[-1], ["hey_jarvis", "hey_dot"])
        self.relay.ask.assert_awaited_once_with("What time is it?")

    async def test_jarvis_preempts_pending_dot_verification(self):
        verifying = asyncio.Event()

        async def held_verifier(_audio):
            verifying.set()
            await asyncio.Event().wait()

        with patch.object(wake_receiver, "transcribe", held_verifier):
            old_task = await self.start_turn()
            await asyncio.wait_for(verifying.wait(), timeout=1)
            result = await asyncio.wait_for(
                self.receiver.start("", 0, None, "Hey Jarvis"), timeout=1
            )
            self.assertEqual(result, 0)
            self.assertTrue(old_task.done())
            self.assertEqual(self.receiver._wake_phrase, "hey jarvis")
            self.assertTrue(self.receiver._verified)
        self.relay.ask.assert_not_awaited()

    async def test_missing_preroll_is_rejected_before_capture(self):
        self.assertIsNone(await self.receiver.start("", 0, None, "Hey Dot"))
        self.assertIsNone(self.receiver._pcm)
        self.relay.ask.assert_not_awaited()

    async def test_independent_preroll_boundaries_with_split_packets(self):
        primary = b"\x01\x00" * 4
        secondary = b"\x02\x00" * 4
        for primary_size, secondary_size in ((8, 4), (4, 8)):
            with self.subTest(primary=primary_size, secondary=secondary_size):
                detection = VoiceAssistantWakeWordAudio(
                    wake_word_id="hey_dot", audio_bytes=primary_size,
                    audio_bytes2=secondary_size,
                )
                self.assertEqual(await self.receiver.start("", 0, None, "Hey Dot", detection), 0)
                await self.receiver.audio(primary[:4], secondary[:4])
                self.assertFalse(self.receiver._wake_ready.is_set())
                await self.receiver.audio(primary[4:] + primary, None)
                self.assertEqual(self.receiver._wake_ready.is_set(), secondary_size == 4)
                await self.receiver.audio(b"", secondary[4:] + secondary)
                self.assertTrue(self.receiver._wake_ready.is_set())
                self.assertEqual(self.receiver._wake_pcm, primary[:primary_size])
                self.assertEqual(self.receiver._wake_secondary, secondary[:secondary_size])
                self.assertEqual(self.receiver._pcm, (primary + primary)[primary_size:])
                self.assertEqual(self.receiver._live_secondary, (secondary + secondary)[secondary_size:])
                await self.receiver.stop(True)

    async def test_missing_advertised_secondary_cannot_confirm_wake(self):
        detection = VoiceAssistantWakeWordAudio(
            wake_word_id="hey_dot", audio_bytes=8, audio_bytes2=4,
        )
        with patch.object(wake_receiver, "transcribe", AsyncMock(return_value="Hey Dot")) as transcribe:
            self.assertEqual(await self.receiver.start("", 0, None, "Hey Dot", detection), 0)
            await self.receiver.audio(bytes(16), None)
            await asyncio.wait_for(self.receiver._turn, 2)
        transcribe.assert_not_awaited()
        self.relay.ask.assert_not_awaited()
        self.assertEqual(self.puck.events, [wake_receiver.Event.VOICE_ASSISTANT_WAKE_WORD_REJECTED])

    async def test_rejects_invalid_secondary_preroll_length(self):
        for size in (-2, 1, wake_receiver.SAMPLE_RATE * 2 * 3 + 2):
            detection = VoiceAssistantWakeWordAudio(
                wake_word_id="hey_dot", audio_bytes=8, audio_bytes2=size,
            )
            with self.subTest(size=size):
                self.assertIsNone(await self.receiver.start("", 0, None, "Hey Dot", detection))
        self.assertIsNone(self.receiver._turn)


if __name__ == "__main__":
    unittest.main()
