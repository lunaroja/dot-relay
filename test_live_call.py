import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from aioesphomeapi import VoiceAssistantEventType as Event, VoiceAssistantWakeWordAudio
from live_call import BrowserPipe, FRAME_BYTES, LiveCall


class Browser:
    def __init__(self):
        self.active = asyncio.Event()
        self.closed = asyncio.Event()
        self.sent = asyncio.Queue()
        self.process = SimpleNamespace(terminate=lambda: None)

    async def send(self, kind, data=b""):
        await self.sent.put((kind, data))

    async def until(self, _kind):
        await self.active.wait()

    async def play(self, _stream, _speaking):
        await self.closed.wait()

    end = AsyncMock()


class BrowserPipeTest(unittest.IsolatedAsyncioTestCase):
    async def test_remote_hangup_does_not_kill_a_ready_browser(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b"D\x00\x00\x00\x00")
        sender = SimpleNamespace(write=lambda _: self.fail("Already ended; do not send another stop"))
        browser = BrowserPipe(SimpleNamespace(stdin=sender, stdout=reader))
        self.assertEqual(await browser.receive(), (b"D", b""))
        await browser.end()


class LiveCallTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.speaker_closed = asyncio.Event()
        self.browser = Browser()
        self.browser.end = AsyncMock()

        @asynccontextmanager
        async def speaker():
            try:
                yield object()
            finally:
                self.speaker_closed.set()

        puck = SimpleNamespace(
            send_voice_assistant_event=lambda event, data: self.events.append(event),
        )
        self.call = LiveCall(puck, speaker, self.browser)
        self.addAsyncCleanup(self.call.stop, True)
        self.wake = VoiceAssistantWakeWordAudio(wake_word_id="hey_jarvis", audio_bytes=12)

    async def next_frame(self):
        return await asyncio.wait_for(self.browser.sent.get(), 1)

    async def test_two_turns_in_one_call_and_hardware_mute(self):
        self.call.update_mute(False)
        result = await self.call.start("", 0, None, "Hey Jarvis", self.wake)
        self.assertEqual(result, 0)
        self.assertEqual(await self.next_frame(), (b"S", b""))
        first = b"\x01\x01" * (FRAME_BYTES // 2)
        second = b"\x00\x01" * (FRAME_BYTES // 2)
        await self.call.audio(bytes(6), bytes(2))
        await self.call.audio(bytes(6) + first, b"")
        self.assertTrue(self.browser.sent.empty())
        self.browser.active.set()
        self.assertEqual(await self.next_frame(), (b"M", first))
        self.call.set_speaking(True)
        await self.call.audio(first, b"")
        self.assertEqual(await self.next_frame(), (b"M", bytes(FRAME_BYTES)))
        self.call.speaker_until = asyncio.get_running_loop().time() - 1
        self.call.set_speaking(False)
        await self.call.audio(second, b"")
        self.assertEqual(await self.next_frame(), (b"M", second))
        finished = self.call.task
        self.call.update_mute(True)
        await asyncio.gather(finished, return_exceptions=True)
        self.browser.end.assert_awaited_once()
        self.assertTrue(self.speaker_closed.is_set())
        self.assertIsNone(self.call.task)
        self.assertEqual(self.events[-1], Event.VOICE_ASSISTANT_RUN_END)

    async def test_no_call_when_muted_or_without_valid_local_wake(self):
        await self.call.audio(bytes(FRAME_BYTES), None)
        self.assertIsNone(await self.call.start("", 0, None, "Hey Jarvis", self.wake))
        self.call.update_mute(False)
        self.assertIsNone(await self.call.start("", 0, None, "Hey Jarvis"))
        self.assertIsNone(await self.call.start("", 0, None, "Hey Dot", self.wake))
        self.assertTrue(self.browser.sent.empty())
        self.assertEqual(self.events, [])

    async def test_lost_browser_rearms_without_replaying_audio(self):
        self.call.update_mute(False)
        self.assertEqual(await self.call.start("", 0, None, "Hey Jarvis", self.wake), 0)
        self.assertEqual(await self.next_frame(), (b"S", b""))
        self.browser.active.set()
        task = self.call.task
        self.browser.closed.set()
        await asyncio.wait_for(task, 1)
        self.assertIsNone(self.call.task)
        self.assertEqual(self.call.pending_bytes, 0)
        self.assertEqual(await self.call.start("", 0, None, "Hey Jarvis", self.wake), 0)
        self.assertEqual(await self.next_frame(), (b"S", b""))
        self.assertTrue(self.browser.sent.empty())


if __name__ == "__main__":
    unittest.main()
